"""Unit tests for the Lifetimo deals ETL: what is said of a page that could not be read (T-410, points 3 and 5).

No test reaches the site: ``requests.get`` is faked and every BaseETL write goes to a temporary project root, never
to the real data/.
"""

import json
import logging
from pathlib import Path

import pytest
import requests

from src.config.settings import get_settings
from src.etl.deals import lifetimo_etl as etl
from Tests.etl import etl_log_types_support as s

KEYED_PAGE = "https://example.invalid/dealbox?key=NOT-A-REAL-KEY"  # a made-up address and key: no site is asked


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """Send every BaseETL write (data, checkpoints, circuit breaker, run summaries) to tmp_path instead of the real data/."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    yield


def _no_answer(url, **kwargs):
    raise s.http_error(url, kind=requests.ConnectionError)


def _refuses(url, **kwargs):
    raise s.http_error(url, status=503)


class _PageThatCannotBeParsed:
    """A 200 whose body cannot be read: an error of this machine, not of a request."""

    def raise_for_status(self):
        return None

    @property
    def content(self):
        raise TypeError("changed input")


@pytest.mark.parametrize(
    ("get", "said"),
    [
        (_no_answer, "ConnectionError"),
        (_refuses, "HTTPError 503"),
        (lambda url, **kwargs: _PageThatCannotBeParsed(), "TypeError: changed input"),  # a local error keeps its class and its message
    ],
    ids=["no answer", "an error status", "a page that cannot be read"],
)
def test_a_page_that_could_not_be_read_is_logged_by_what_error_text_says_and_extract_answers_nothing_as_before(monkeypatch, caplog, get, said):
    """The handler catches every error and answers an empty list. It used to say of the error its message, which repeats the address and any key in it."""
    etl_instance = etl.LifetimoETL()
    etl_instance.base_url = KEYED_PAGE
    monkeypatch.setattr(etl.requests, "get", get)

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        assert etl_instance.extract() == []

    assert s.loud(caplog, etl_instance.logger.name) == [s.Said("ERROR", f"Failed to fetch Lifetimo page: {said}", False)]


def test_through_a_run_a_failed_request_is_an_empty_run_as_before_and_the_previous_file_stays(monkeypatch, tmp_path):
    """Whether the run fails does not change: the handler answers an empty list, so the base class counts an empty run and loads nothing."""
    monkeypatch.setattr(etl.requests, "get", _refuses)
    etl_instance = etl.LifetimoETL()
    etl_instance.base_url = KEYED_PAGE
    etl_instance.max_retries = 0
    deals_file = tmp_path / "data" / "deals" / "lifetimo_deals.json"
    deals_file.parent.mkdir(parents=True)
    deals_file.write_text('[{"title": "Kept"}]', encoding="utf-8")

    metrics = etl_instance.run()

    assert metrics.is_successful is False
    summary = json.loads((Path(etl_instance.output_dir) / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert (summary["status"], summary["success"], summary["error_count"], summary["errors_detail"]) == ("empty", False, 0, [])
    assert deals_file.read_text(encoding="utf-8") == '[{"title": "Kept"}]'
