"""Unit tests for the Lifetimo deals ETL: a page that could not be read fails the run, and what is said of the error (T-410).

The handler of the request used to answer an empty list, which the base class counts as an empty run: the orchestrator printed
``SUCCESS``, and only the third run in a row failed. The error comes out of ``extract()`` now (``AGENTS.md``, "Fail loudly"):
the base class asks the page again, ends the run with it, and the file of the run before stays.

No test reaches the site: ``requests.get`` is faked and every BaseETL write goes to a temporary project root, never
to the real data/.
"""

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest
import requests

import src.etl.base as etl_base
from src.config.settings import get_settings
from src.etl.deals import lifetimo_etl as etl
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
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


# How the page fails: what ``requests.get`` does, the class of the error that comes out of ``extract()``, and what ``error_text`` says of it.
PAGE_READINGS = [
    pytest.param(_no_answer, requests.ConnectionError, "ConnectionError", id="no answer"),
    pytest.param(_refuses, requests.HTTPError, "HTTPError 503", id="an error status"),
    pytest.param(lambda url, **kwargs: _PageThatCannotBeParsed(), TypeError, "TypeError: changed input", id="a page that cannot be read"),  # a local error keeps its class and its message
]
PREVIOUS = b'[{"title": "Kept"}]'  # what the run before left in the deals file


def _says_nothing_of_the_page(*texts: str) -> None:
    """``texts`` hold neither the address of the page nor its key: the message of a request error repeats both."""
    for text in texts:
        assert "example.invalid" not in text and "NOT-A-REAL-KEY" not in text, text


@pytest.mark.parametrize(("get", "comes_out", "said"), PAGE_READINGS)
def test_a_page_that_could_not_be_read_is_logged_by_what_error_text_says_and_its_error_comes_out_of_extract(monkeypatch, caplog, get, comes_out, said):
    """The handler catches every error and used to answer an empty list. Its line says what ``error_text`` says (a request error by its class alone, never the address), and the error is raised again."""
    etl_instance = etl.LifetimoETL()
    etl_instance.base_url = KEYED_PAGE
    monkeypatch.setattr(etl.requests, "get", get)

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        with pytest.raises(comes_out) as raised:
            etl_instance.extract()

    assert error_text(raised.value) == said
    assert s.loud(caplog, etl_instance.logger.name) == [s.Said("ERROR", f"Failed to fetch Lifetimo page: {said}", False)]
    _says_nothing_of_the_page(caplog.text)


@pytest.mark.parametrize(("get", "comes_out", "said"), PAGE_READINGS)
def test_through_a_run_a_page_that_could_not_be_read_fails_the_run_and_the_previous_file_stays(monkeypatch, tmp_path, caplog, get, comes_out, said):
    """The base class asks the page again and then ends the run with the error: its summary says ``failed`` and names the error, no deal and no checkpoint is written, and the deals file of the run before stays byte for byte."""
    asked = []

    def asking(url, **kwargs):
        asked.append(url)
        return get(url, **kwargs)

    monkeypatch.setattr(etl.requests, "get", asking)
    monkeypatch.setattr(etl_base.time, "sleep", lambda seconds: None)  # the base class waits between two attempts: not here
    etl_instance = etl.LifetimoETL()
    etl_instance.base_url = KEYED_PAGE
    deals_file = tmp_path / "data" / "deals" / "lifetimo_deals.json"
    deals_file.parent.mkdir(parents=True)
    deals_file.write_bytes(PREVIOUS)

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        with pytest.raises(ETLError):
            etl_instance.run()

    assert len(asked) == etl_instance.max_retries + 1  # asked once and again as many times as the base class retries a stage
    assert etl_instance.metrics.is_successful is False and etl_instance.metrics.records_loaded == 0
    summary = json.loads((Path(etl_instance.output_dir) / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert (summary["status"], summary["success"], summary["records_loaded"], summary["error_count"]) == ("failed", False, 0, 1)
    assert [(entry["type"], entry["message"]) for entry in summary["errors_detail"]] == [(comes_out.__name__, said)]  # the class of the error, and what error_text says
    assert [path.name for path in Path(etl_instance.output_dir).iterdir() if not path.name.startswith("run_summary_")] == []  # under output/: the summaries alone
    assert not (etl_instance.checkpoint_dir / "latest.json").exists()  # a failed run leaves no checkpoint behind
    assert [path.name for path in deals_file.parent.iterdir()] == ["lifetimo_deals.json"] and deals_file.read_bytes() == PREVIOUS  # no deal is written
    _says_nothing_of_the_page(caplog.text, json.dumps(summary))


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
