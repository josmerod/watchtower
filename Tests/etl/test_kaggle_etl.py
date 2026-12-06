"""The Kaggle ETL reads the public lists of datasets without a key (T-299).

Until 2026-12-02 it wrote two invented records every cycle. No network here: the session is a stub that answers
from a dict keyed by the page it is asked for, and the run is rooted at ``tmp_path``.
"""

import json
import logging
from pathlib import Path
from typing import Any

import pytest
import requests

from src.config.settings import get_settings
from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.expanded import kaggle_etl
from src.etl.expanded.kaggle_etl import LIST_URL, KaggleETL, dataset_record
from src.exceptions.etl import ETLError
from src.services.data_loader import EXPANDED_SOURCES_CONFIG
from Tests.etl import etl_log_types_support as s


def _api_item(number: int, **extra: Any) -> dict[str, Any]:
    """A dataset as the list answers it, mirrors included (``titleNullable``, ``hasTitle``…)."""
    ref = f"owner{number}/dataset-{number}"
    return {
        "id": 1000 + number,
        "ref": ref,
        "title": f"Dataset {number}",
        "titleNullable": f"Dataset {number}",
        "hasTitle": True,
        "subtitle": "",
        "subtitleNullable": "",
        "hasSubtitle": True,
        "creatorName": f"Owner {number}",
        "creatorNameNullable": f"Owner {number}",
        "ownerName": f"Owner {number}",
        "ownerRef": f"owner{number}",
        "url": f"https://www.kaggle.com/datasets/{ref}",
        "urlNullable": f"https://www.kaggle.com/datasets/{ref}",
        "lastUpdated": f"2026-12-02T15:5{number}:56.437Z",
        "downloadCount": 10 * number,
        "voteCount": number,
        "viewCount": 100 * number,
        "kernelCount": number % 3,
        "usabilityRating": 0.8235294,
        "usabilityRatingNullable": 0.8235294,
        "licenseName": "CC0: Public Domain",
        "licenseNameNullable": "CC0: Public Domain",
        "totalBytes": 486194,
        "totalBytesNullable": 486194,
        "isFeatured": False,
        "isPrivate": False,
        "currentVersionNumber": 4,
        "currentVersionNumberNullable": 4,
        "tags": [
            {
                "name": "optimization",
                "nameNullable": "optimization",
                "hasName": True,
                "fullPath": "techniques and methods > optimization",
                "fullPathNullable": "techniques and methods > optimization",
                "datasetCount": 500,
            },
            {"name": "", "hasName": True},
        ],
        "files": [],
        "versions": [],
        **extra,
    }


class _Response:
    def __init__(self, status: int, payload: Any) -> None:
        self.status_code, self._payload = status, payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error for url: {LIST_URL}")

    def json(self) -> Any:
        return self._payload


class _Session:
    """Answers each page from ``pages`` keyed by ``sort_by,page``; remembers what was asked and the headers it carried."""

    def __init__(self, pages: dict[tuple[str, int], Any] | None = None) -> None:
        self.pages = pages or {}
        self.headers: dict[str, str] = {}
        self.asked: list[tuple[str, int]] = []

    def get(self, url: str, timeout: float | None = None) -> _Response:
        query = dict(part.split("=", 1) for part in url.split("?", 1)[1].split("&"))
        key = (query["sort_by"], int(query["page"]))
        self.asked.append(key)
        answer = self.pages.get(key, _Response(200, []))
        return answer if isinstance(answer, _Response) else _Response(200, answer)


@pytest.fixture(autouse=True)
def _isolated_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> _Session:
    """The ETL opens a real session; its ``get`` is what answers from the pages."""
    stub = _Session()

    def get(real: requests.Session, url: str, timeout: float | None = None) -> _Response:
        stub.headers.update(real.headers)
        return stub.get(url, timeout)

    monkeypatch.setattr(requests.Session, "get", get)
    return stub


def _pages() -> dict[tuple[str, int], list[dict[str, Any]]]:
    return {
        ("hottest", 1): [_api_item(1), _api_item(2)],
        ("hottest", 2): [_api_item(3)],
        ("published", 1): [_api_item(1), _api_item(4)],  # the first again: it is hot and new
        ("published", 2): [_api_item(5)],
        ("published", 3): [],  # nothing left: the last page asked
    }


def test_the_listings_are_asked_in_order_a_second_apart_under_the_clients_name(session: _Session) -> None:
    session.pages = _pages()
    etl = KaggleETL()

    records = etl.extract()

    assert session.asked == [("hottest", 1), ("hottest", 2), ("published", 1), ("published", 2), ("published", 3)]
    assert session.headers["User-Agent"] == SCRAPER_BRANDED_USER_AGENT and session.headers["Accept"] == "application/json"
    assert [r["original_id"] for r in records] == ["owner1/dataset-1", "owner2/dataset-2", "owner3/dataset-3", "owner4/dataset-4", "owner5/dataset-5"]
    assert records[0]["metadata"]["listings"] == ["hottest", "published"] and records[1]["metadata"]["listings"] == ["hottest"]


def test_no_wait_before_the_first_request_and_one_between_every_two(session: _Session, monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(kaggle_etl.time, "sleep", lambda seconds: sleeps.append(seconds))
    session.pages = _pages()

    KaggleETL().extract()

    assert sleeps == [kaggle_etl.REQUEST_DELAY_SECONDS] * 4


def test_a_listing_that_repeats_itself_is_not_asked_further(session: _Session) -> None:
    """Page 2 of a listing is page 1 again: there are no more pages, and the third is never asked."""
    session.pages = {("hottest", 1): [_api_item(1)], ("hottest", 2): [_api_item(1)], ("published", 1): [_api_item(2)], ("published", 2): [_api_item(2)], ("published", 3): [_api_item(9)]}

    records = KaggleETL().extract()

    assert session.asked == [("hottest", 1), ("hottest", 2), ("published", 1), ("published", 2)]
    assert [r["original_id"] for r in records] == ["owner1/dataset-1", "owner2/dataset-2"]


def test_a_page_without_a_usable_ref_or_title_is_left_out(session: _Session) -> None:
    session.pages = {("hottest", 1): [_api_item(1), {"id": 7, "title": "No ref"}, {"ref": "x/y"}, "not a dict"], ("published", 1): [_api_item(2)]}

    records = KaggleETL().extract()

    assert [r["original_id"] for r in records] == ["owner1/dataset-1", "owner2/dataset-2"]


@pytest.mark.parametrize("answer", [_Response(401, {"code": 401, "message": "Unauthenticated"}), _Response(403, {"code": 403}), _Response(429, {"code": 429}), _Response(200, {"not": "a list"})])
def test_a_refusal_fails_the_run_instead_of_looking_empty(session: _Session, answer: Any) -> None:
    """A failed request is an error of the run, never an empty answer: the streak rule and the summary must see it."""
    session.pages = {("hottest", 1): answer}

    with pytest.raises(ETLError) as refused:
        KaggleETL().extract()
    assert "hottest, page 1" in str(refused.value)


def test_the_record_follows_the_model_and_keeps_the_api_fields_once() -> None:
    record = dataset_record(_api_item(3), "hottest")

    assert record["dataset_id"] == "1003" and record["original_id"] == "owner3/dataset-3"
    assert record["creator_id"] == "owner3" and record["creator_name"] == "Owner 3"
    assert record["total_downloads"] == 30 and record["total_votes"] == 3 and record["total_views"] == 300 and record["total_kernels"] == 0
    assert record["size_bytes"] == 486194 and record["file_count"] == 0 and record["usability_rating"] == 0.8235294
    assert record["tags"] == ["optimization"] and record["categories"] == ["techniques and methods > optimization"]
    assert record["license_name"] == "CC0: Public Domain" and record["last_updated"] == "2026-12-02T15:53:56.437Z"
    assert record["api_created_at"] is None  # the listing does not say it: nothing is invented
    metadata = record["metadata"]
    assert metadata["listings"] == ["hottest"] and metadata["isFeatured"] is False and metadata["currentVersionNumber"] == 4
    assert not [key for key in metadata if key.endswith("Nullable") or key.startswith("has")]  # the mirrors of the API are dropped
    assert "Sample" not in json.dumps(record)


# What is said of a request that failed (T-410, points 3 and 5): the line that closes the run, at the end of the real flow above.
KEYED_LIST = "https://example.invalid/datasets/list?key=NOT-A-REAL-KEY"  # made up, and so is its key: it stands in for the listing


def test_the_line_that_closes_a_failed_run_names_the_listing_that_could_not_be_read_and_its_frames_never_the_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    """A refused listing fails the run. The stage raises its own error, built from its words and from what ``error_text`` says of the request's, and chains nothing: the run summary, the base class and ``main`` keep those words. With the request error beneath it, each would say ``ETLError`` alone. The line says the class, the words and the frames of where it happened, and prints no traceback."""
    monkeypatch.setattr(kaggle_etl, "LIST_URL", KEYED_LIST)
    monkeypatch.setattr(kaggle_etl.time, "sleep", lambda seconds: None)  # the base class waits between two attempts of a stage: nobody waits here

    def refusing(self, url: str, timeout: float | None = None) -> Any:
        raise s.http_error(url, status=503)

    monkeypatch.setattr(requests.Session, "get", refusing)
    with caplog.at_level(logging.WARNING), pytest.raises(ETLError) as failed:
        kaggle_etl.main()

    said = "Kaggle datasets list (hottest, page 1) could not be read: HTTPError 503"  # the listing by its name and its page, the answer by its status: never the address (T-410)
    assert str(failed.value) == f"ETL process 'kaggle' failed: ETLError: {said}"
    loud = s.loud(caplog, kaggle_etl.logger.name)
    assert len(loud) == 1 and not loud[0].traceback, loud
    lines = loud[0].message.splitlines()
    assert lines[0] == f"ETL failed: ETLError: ETL process 'kaggle' failed: ETLError: {said}" and lines[1] == "Traceback (most recent call last):"
    assert any(entry.rstrip().endswith("in _get_page") for entry in lines if entry.startswith('  File "'))
    assert lines[-1] == f"src.exceptions.etl.ETLError: ETLError: ETL process 'kaggle' failed: ETLError: {said}"  # the class, then what error_text says of the error the base class raised
    assert "example.invalid" not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text
    (summary,) = tmp_path.rglob("run_summary_latest.json")
    assert json.loads(summary.read_text(encoding="utf-8"))["errors_detail"][0]["message"] == f"ETLError: {said}"


def test_the_run_writes_real_records_under_the_isolated_root(session: _Session, tmp_path: Path) -> None:
    session.pages = _pages()
    etl = KaggleETL()

    metrics = etl.run()

    assert metrics.records_loaded == 5  # titles that look alike never lose a record: a dataset is its ref
    assert metrics.duplicates_removed == 0
    latest = tmp_path / "data" / "kaggle" / "output" / "kaggle_latest.json"
    items = json.loads(latest.read_text(encoding="utf-8"))
    assert [item["title"] for item in items] == ["Dataset 1", "Dataset 2", "Dataset 3", "Dataset 4", "Dataset 5"]
    assert items[0]["last_updated"] == "2026-12-02T15:51:56.437000Z"  # aware UTC, as the readers take it
    assert items[0]["metadata"]["listings"] == ["hottest", "published"]
    assert len(list(latest.parent.glob("kaggle_2*.json"))) == 1
    counters = json.loads((latest.parent / "kaggle_metrics.json").read_text(encoding="utf-8"))
    assert counters["total_datasets_discovered"] == 5 and counters["total_downloads"] == 10 * (1 + 2 + 3 + 4 + 5) and counters["total_views"] == 1500
    assert counters["category_distribution"] == {"techniques and methods > optimization": 5}


def test_the_registry_dates_a_dataset_by_its_last_update() -> None:
    """No tab reads Kaggle; the unified API does, and says when the dataset was last updated (T-307's ``date_field``)."""
    assert EXPANDED_SOURCES_CONFIG["kaggle"]["date_field"] == "last_updated"
