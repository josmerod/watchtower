"""Unit tests for the Lifetimo deals ETL: what is said of a page that could not be read (T-410, points 3 and 5).

No test reaches the site: ``requests.get`` is faked and every BaseETL write goes to a temporary project root, never
to the real data/.
"""

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest
import requests

from src.config.settings import get_settings
from src.etl.deals import lifetimo_etl as etl
from Tests.etl import etl_log_types_support as s
from Tests.etl.clocks import madrid_clock, utc_clock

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


# The stamp of a deal names its zone (T-409). ``LifetimeDeal.last_checked_at`` is typed ``Stamp``: ``model_dump()`` holds a STRING there, already with
# its zone, and the line that called ``.isoformat()`` on that string raised inside a handler that only warns, so every deal was dropped.

FROZEN = datetime(2026, 12, 6, 17, 5, tzinfo=UTC)  # 18:05 in Madrid in December
ONE_RAW_DEAL = {"deal_id": "one", "title": "One deal", "url": "https://example.invalid/deals/one", "description": "What the deal is about", "date_str": "05/12/2026", "categories": ["ai", "productivity"]}  # a made-up address: no site is asked
ONE_DEAL_PAGE = b"""
<article class="elementor-post platform-ai platform-productivity">
  <h3 class="elementor-post__title"><a href="https://example.invalid/deals/one">One deal</a></h3>
  <div class="elementor-post__excerpt">What the deal is about</div>
  <span class="elementor-post-date">05/12/2026</span>
</article>
"""


def _one_deal_page(url, **kwargs):
    """A 200 whose page lists one deal."""

    class _Page:
        content = ONE_DEAL_PAGE

        def raise_for_status(self):
            return None

    return _Page()


def test_one_deal_goes_in_and_one_comes_out_with_its_stamp_naming_its_zone(monkeypatch):
    """One raw deal, one record: ``last_checked_at`` says UTC and names the instant of the clock, and the source's date stays as it came."""
    etl_instance = etl.LifetimoETL()
    monkeypatch.setattr(etl, "datetime", madrid_clock(FROZEN))

    rows = etl_instance.transform([ONE_RAW_DEAL])

    assert [(row["title"], row["last_checked_at"]) for row in rows] == [("One deal", "2026-12-06T17:05:00+00:00")]
    assert rows[0]["published_at"] == "2026-12-05T00:00:00+00:00"  # the day the page states: the source's date


@pytest.mark.parametrize("clock", [madrid_clock, utc_clock], ids=["under Madrid's clock", "under UTC's clock"])
def test_the_file_names_the_zone_and_the_instant_whatever_the_clock_of_the_machine(tmp_path, monkeypatch, clock):
    """The run writes ``data/deals/lifetimo_deals.json`` under the temporary root; the file is read back with the real ``datetime``."""
    monkeypatch.setattr(etl, "datetime", clock(FROZEN))
    monkeypatch.setattr(etl.requests, "get", _one_deal_page)
    etl_instance = etl.LifetimoETL()
    etl_instance.max_retries = 0

    metrics = etl_instance.run()

    assert metrics.records_loaded == 1
    saved = json.loads((tmp_path / "data" / "deals" / "lifetimo_deals.json").read_text(encoding="utf-8"))
    assert [deal["last_checked_at"] for deal in saved] == ["2026-12-06T17:05:00+00:00"]  # the same text under both clocks
    assert datetime.fromisoformat(saved[0]["last_checked_at"]) == FROZEN
