"""What the Stack Exchange ETL says of an error (T-410), and what it does when no site answers (T-415).

The ETL puts its key in the query string of the address it asks for, and the message of a failed request repeats the
whole address. Two of its lines printed that message: the one that says a site could not be fetched (``extract``) and
the one that says the run failed (``main``, with ``exc_info=True``: the traceback printed every message of the chain).

Each says now what ``error_text`` says: the class of the error with its HTTP status, and its message when the error is
a local one. The line of a failed run carries the frames of the error (``error_frames``) instead of a traceback, and
the run fails as before.

A run where every site fails used to end as an empty one: ``extract`` caught the error of each site, said its line and
returned an empty list, and the base class counted an empty run (it fails at the third in a row) instead of failing for
its cause. Now ``extract`` raises when no site answered, as the aggregators of several feeds do: through the base class
the run fails, its summary says ``failed`` with the class of the error, and the previous file is kept byte for byte. The
stage also says its request gave up, as ``fetch_url`` says it (T-401), so the base class starts it once and not four
times. A site that answers with no question has answered: a run where every site answers with nothing stays an empty run,
and a site that fails beside one that answers costs its line and its detail, as before. An ``HTTPError`` raised without
a response used to crash on ``e.response.status_code``; it is raised as it is.

Every address here is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``). No request
leaves this file: the session of the ETL is replaced, and the folders of the ETL go to the isolated root that
``Tests/etl/conftest.py`` gives every test.
"""

import json
import logging
import time
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from src.etl.base import ETLError
from src.etl.expanded import stackexchange_etl
from src.etl.expanded.stackexchange_etl import StackExchangeETL
from src.utils.logging import StructuredFormatter

HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"
BASE = f"https://{HOST}/2.3"  # stands in for the API: the ETL builds the address it asks for from it
RUN_LOGGER = "StackExchangeETL"  # the name ``main`` gives its logger
SITES = ["stackoverflow", "serverfault"]  # two sites: one can fail while the other answers


def _nothing_read(sites: int) -> str:
    """What the stage raises when every site failed: it names no site and no address, so it reaches the lines and the files whole."""
    return f"Stack Exchange ETL read nothing: none of the {sites} sites asked could be read; nothing was saved and the previous file is kept"


def _refusal(address: str, status: int = 503, **params: str) -> requests.exceptions.HTTPError:
    """The error a refusal leaves, as ``requests`` writes it: its message repeats the whole address asked for, its query string included."""
    reasons = {429: "Too Many Requests", 503: "Service Unavailable"}
    asked = requests.Request("GET", address, params=params).prepare()
    answer = requests.Response()
    answer.status_code = status
    answer.reason = reasons[status]
    answer.url = asked.url
    with pytest.raises(requests.exceptions.HTTPError) as raised:
        answer.raise_for_status()
    return raised.value


class _SessionThatRefuses:
    """A session whose every request is refused, and which keeps what it was asked for."""

    def __init__(self) -> None:
        self.asked: list[requests.PreparedRequest] = []

    def get(self, url: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> requests.Response:
        self.asked.append(requests.Request("GET", url, params=params).prepare())
        raise _refusal(self.asked[-1].url)


def _says_nothing_of_it(*texts: str) -> None:
    """``texts`` hold neither the address, nor the key, nor the reason of the answer: nothing of the message of the request error."""
    for text in texts:
        assert HOST not in text and KEY not in text and "Service Unavailable" not in text and "Too Many Requests" not in text, text


def _etl_refusing_every_site() -> tuple[StackExchangeETL, _SessionThatRefuses]:
    """The ETL with one site, a made-up key, the made-up API and a session that refuses."""
    etl = StackExchangeETL(sites=["stackoverflow"], api_key=KEY, retry_delay=0)
    etl.base_url = BASE
    session = _SessionThatRefuses()
    etl._http_session = session
    return etl, session


def test_a_failed_request_of_one_site_is_logged_by_its_site_and_its_class_and_never_by_its_address_or_its_key(caplog: pytest.LogCaptureFixture) -> None:
    """The line of ``extract``. The key travels in the query string of the address, and the message of the error repeats all of it.

    The site is the only one, so nothing was read: the stage says that line and then raises (T-415)."""
    etl, session = _etl_refusing_every_site()

    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError) as failed:
            etl.extract()

    assert str(failed.value) == _nothing_read(1)
    assert len(session.asked) == 1 and f"key={KEY}" in session.asked[0].url  # the premise: the key is in the address
    said = [record.getMessage() for record in caplog.records if record.getMessage().startswith("Failed to fetch site")]
    assert said == ["Failed to fetch site 'stackoverflow': HTTPError 503"]
    assert (etl.api_metrics.failed_requests, etl.api_metrics.successful_requests) == (1, 0)  # the count does not change
    _says_nothing_of_it(caplog.text, str(failed.value), *(str(record.__dict__) for record in caplog.records))


def test_a_failed_run_is_logged_by_the_class_of_its_error_and_its_frames_and_still_fails(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line of ``main``: what the base class raises when a stage keeps failing, frames included, and the run fails as before."""
    monkeypatch.setattr(time, "sleep", MagicMock())  # the pauses before each new attempt of the stage: nobody waits

    def refusing(self) -> list[dict[str, Any]]:
        raise _refusal(f"{BASE}/questions", site="stackoverflow", key=KEY)

    monkeypatch.setattr(StackExchangeETL, "extract", refusing)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(ETLError) as failed:
            stackexchange_etl.main()

    assert str(failed.value) == "ETL process 'stackexchange' failed: HTTPError 503"
    lines = [record for record in caplog.records if record.getMessage().startswith("ETL failed")]
    assert len(lines) == 1
    line = lines[0]
    said = line.getMessage()
    assert said.startswith("ETL failed: ETLError: ETL process 'stackexchange' failed: HTTPError 503\nTraceback (most recent call last):\n")
    frames = [entry for entry in said.splitlines() if entry.startswith('  File "')]
    assert frames and any(entry.rstrip().endswith("in refusing") for entry in frames)  # where the error was raised
    assert said.rstrip("\n").endswith("src.exceptions.etl.ETLError: ETLError: ETL process 'stackexchange' failed: HTTPError 503")  # the class, then what error_text says
    assert line.exc_info is None  # no traceback object on the record either: it quotes every message of the chain
    _says_nothing_of_it(said, caplog.text, str(line.__dict__), StructuredFormatter().format(line))


# --- A run where no site answers fails for its cause (T-415) ---


class _Answer:
    """An answer of 200 whose body is the JSON the API gives: its ``items`` are the questions."""

    status_code = 200

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self._items = items

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return {"items": [dict(item) for item in self._items]}  # the ETL writes into each question: a copy every time


class _Session:
    """The session of the ETL, told per site what to answer: the questions given, or the error a callable makes.

    ``asked`` keeps the sites in the order they were asked.
    """

    def __init__(self, **answers: Any) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def get(self, url: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> _Answer:
        site = params["site"]
        self.asked.append(site)
        answer = self.answers[site]
        if callable(answer):
            raise answer()
        return _Answer(answer)

    def close(self) -> None:
        return None


def _refusing(site: str, status: int = 503) -> Any:
    """What the session does when ``site`` is asked: it raises a new refusal, whose message repeats the whole address, the key included."""
    return lambda: _refusal(f"{BASE}/questions", status=status, site=site, key=KEY)


def _no_response() -> requests.exceptions.HTTPError:
    """An ``HTTPError`` raised without an answer attached, as one built by hand is. Its message is made up."""
    return requests.exceptions.HTTPError("429 Client Error: Too Many Requests")


def _question(number: int, title: str) -> dict[str, Any]:
    """A raw question as the API hands it over. Its address is made up."""
    return {"question_id": number, "title": title, "link": f"https://{HOST}/questions/{number}", "tags": ["python"], "score": 3, "answer_count": 1, "creation_date": 1793524018}


def _etl(session: _Session, monkeypatch: pytest.MonkeyPatch) -> StackExchangeETL:
    """The ETL with both sites, the made-up API and key, and ``session``.

    Nobody waits: not the two seconds the ETL takes after a site answers, not the ones the base class takes before a new attempt of a stage.
    """
    monkeypatch.setattr(time, "sleep", MagicMock())
    etl = StackExchangeETL(sites=SITES, api_key=KEY, retry_delay=0)
    etl.base_url = BASE
    etl._http_session = session
    return etl


def _site_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The lines of ``extract``, one per site that failed."""
    return [record.getMessage() for record in caplog.records if record.getMessage().startswith("Failed to fetch site")]


def _details(etl: StackExchangeETL) -> list[tuple[str, str, dict[str, Any]]]:
    """What the ETL wrote of its errors: the message, the type and the context of each detail."""
    return [(entry["message"], entry["type"], entry["context"]) for entry in etl.metrics.errors_detail]


def _summary(etl: StackExchangeETL) -> tuple[dict[str, Any], str]:
    """The summary of the last run and its text, as the Metrics tab reads them."""
    text = (etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8")
    return json.loads(text), text


def _files_a_reader_opens(etl: StackExchangeETL) -> dict[str, bytes]:
    """The files ``load`` writes under ``output/``, name and bytes: the dated copy, the latest one and the metrics."""
    return {path.name: path.read_bytes() for path in etl.output_dir.glob("stackexchange*.json")}


def _counting_the_stage(etl: StackExchangeETL, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Wrap ``extract`` so that each time the base class starts the stage leaves a mark. The list is the passes of the stage."""
    started: list[int] = []
    extract = etl.extract

    def counting() -> list[dict[str, Any]]:
        started.append(1)
        return extract()

    monkeypatch.setattr(etl, "extract", counting)
    return started


def test_when_no_site_answers_the_stage_raises_after_saying_the_line_of_each_site(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Every request raised: nothing was read. Each site keeps its line and its detail, and the stage raises instead of returning an empty list."""
    session = _Session(stackoverflow=_refusing("stackoverflow"), serverfault=_refusing("serverfault"))
    etl = _etl(session, monkeypatch)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError) as failed:
            etl.extract()

    assert str(failed.value) == _nothing_read(len(SITES))
    assert failed.value.__cause__ is None and failed.value.__context__ is None  # no request error beneath it: its message stays whole wherever it is said
    assert session.asked == SITES  # every site was asked, once
    assert _site_lines(caplog) == ["Failed to fetch site 'stackoverflow': HTTPError 503", "Failed to fetch site 'serverfault': HTTPError 503"]
    assert _details(etl) == [("Site failed: stackoverflow", "HTTPError", {"site": "stackoverflow"}), ("Site failed: serverfault", "HTTPError", {"site": "serverfault"})]
    _says_nothing_of_it(caplog.text, str(failed.value), *(str(record.__dict__) for record in caplog.records))


def test_through_run_a_run_where_no_site_answers_fails_says_so_in_its_summary_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """What the base class does with the error: the run fails, its summary says ``failed`` and names the class of each site's error and then the class of what the stage raised, and nothing of the previous files moves."""
    etl = _etl(_Session(stackoverflow=[_question(1, "First"), _question(2, "Second")], serverfault=[_question(3, "Third")]), monkeypatch)
    etl.run()  # a run that went well wrote what a reader opens
    written = _files_a_reader_opens(etl)
    (dated,) = [name for name in written if name.removeprefix("stackexchange_")[0].isdigit()]
    assert sorted(written) == sorted(["stackexchange_latest.json", "stackexchange_metrics.json", dated])  # the premise: three files
    refusing = _Session(stackoverflow=_refusing("stackoverflow"), serverfault=_refusing("serverfault"))
    etl._http_session = refusing  # a run closes the session it used, and the next one would open a real one

    with caplog.at_level(logging.WARNING):
        with pytest.raises(ETLError) as failed:
            etl.run()

    assert str(failed.value) == f"ETL process 'stackexchange' failed: RuntimeError: {_nothing_read(len(SITES))}"
    assert refusing.asked == SITES  # each site was asked once: the stage said its request gave up, and the base class started it no more
    summary, summary_text = _summary(etl)
    assert (summary["status"], summary["success"], summary["records_loaded"]) == ("failed", False, 0)
    said = [(entry["type"], entry["message"]) for entry in summary["errors_detail"]]
    assert said[-1] == ("RuntimeError", f"RuntimeError: {_nothing_read(len(SITES))}")  # the class of the error, and its message: a local one keeps it
    assert said[:-1] == [("HTTPError", f"Site failed: {site}") for site in SITES]  # one detail per site, with the class of its cause
    assert "in extract" in summary["errors_detail"][-1]["stack_trace"]  # and the frames of where it was raised
    assert _files_a_reader_opens(etl) == written  # byte for byte, and no dated copy more
    assert etl.circuit_breaker.state.failure_count == 1  # a failed run counts for the breaker; an empty run left it as it was
    metrics_texts = [path.read_text(encoding="utf-8") for path in (etl.data_dir.parent / "metrics").rglob("*.json")]
    assert len(metrics_texts) >= 3  # the aggregate, and the per-ETL metrics: the timestamped one and the latest one
    _says_nothing_of_it(caplog.text, str(failed.value), summary_text, *metrics_texts, *(str(record.__dict__) for record in caplog.records))


def test_through_run_a_total_outage_asks_its_sites_once_and_the_stage_is_not_started_again(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The stage says its request gave up (T-401), and the base class, which starts a failed stage again three times, starts it once.

    Every site was asked and none answered: a new pass would ask all of them again and fail the same way. Without that word from the stage, a run asked each
    site four times, and left four lines and four details per site in the log and in the summary.
    """
    refusing = _Session(stackoverflow=_refusing("stackoverflow"), serverfault=_refusing("serverfault"))
    etl = _etl(refusing, monkeypatch)
    started = _counting_the_stage(etl, monkeypatch)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(ETLError) as failed:
            etl.run()

    assert started == [1]  # the stage was started once
    assert refusing.asked == SITES  # each site was asked one time
    assert _site_lines(caplog) == [f"Failed to fetch site '{site}': HTTPError 503" for site in SITES]  # one line per site
    # The line of the base class when it does not start the stage again, and no other that speaks of a new attempt
    said = [record.getMessage() for record in caplog.records if record.getMessage().startswith("extract failed")]
    assert said == [f"extract failed, its request gave up: RuntimeError: {_nothing_read(len(SITES))}"]
    summary, summary_text = _summary(etl)
    assert summary["status"] == "failed"
    assert [(entry["type"], entry["message"]) for entry in summary["errors_detail"]] == [("HTTPError", f"Site failed: {site}") for site in SITES] + [("RuntimeError", f"RuntimeError: {_nothing_read(len(SITES))}")]
    _says_nothing_of_it(caplog.text, str(failed.value), summary_text, *(str(record.__dict__) for record in caplog.records))


def test_a_site_that_fails_beside_one_that_answers_costs_its_line_and_its_detail_and_the_run_goes_on(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """As before: the other site's questions are the run's, and the one that failed is said by its site and kept in the details."""
    session = _Session(stackoverflow=[_question(1, "Answered")], serverfault=_refusing("serverfault"))
    etl = _etl(session, monkeypatch)

    with caplog.at_level(logging.WARNING):
        questions = etl.extract()

    assert [question["title"] for question in questions] == ["Answered"]
    assert _site_lines(caplog) == ["Failed to fetch site 'serverfault': HTTPError 503"]
    assert _details(etl) == [("Site failed: serverfault", "HTTPError", {"site": "serverfault"})]
    assert (etl.api_metrics.successful_requests, etl.api_metrics.failed_requests) == (1, 1)
    _says_nothing_of_it(caplog.text, *(str(record.__dict__) for record in caplog.records))

    etl.run()  # through the base class, on the same session: nothing is raised

    summary, summary_text = _summary(etl)
    assert (summary["status"], summary["records_loaded"]) == ("ok", 1)
    assert [(entry["message"], entry["type"]) for entry in summary["errors_detail"]] == [("Site failed: serverfault", "HTTPError")]
    assert session.asked == SITES * 2  # the first run asked each site once, and this one once more
    _says_nothing_of_it(summary_text)


def test_a_site_that_answers_with_no_question_has_answered_and_the_run_is_empty_as_before(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """An answer with no question is an answer: no site failed, the stage returns an empty list, and the base class counts an empty run, as it did."""
    session = _Session(stackoverflow=[], serverfault=[])
    etl = _etl(session, monkeypatch)

    with caplog.at_level(logging.WARNING):
        assert etl.extract() == []

    assert session.asked == SITES and _site_lines(caplog) == [] and _details(etl) == []
    assert (etl.api_metrics.successful_requests, etl.api_metrics.failed_requests) == (2, 0)

    etl.run()  # through the base class: the first empty run of a streak ends without raising

    summary, _ = _summary(etl)
    assert (summary["status"], summary["empty_streak"], summary["records_loaded"]) == ("empty", 1, 0)
    assert summary["errors_detail"] == [] and etl.circuit_breaker.state.failure_count == 0


def test_with_no_site_to_ask_nothing_failed_and_nothing_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """The constructor never leaves the ETL without a site, so this comes by assignment only: no site failed, so the stage does not raise."""
    etl = _etl(_Session(), monkeypatch)
    etl.sites = []

    assert etl.extract() == [] and _details(etl) == []


def test_an_http_error_without_a_response_is_raised_as_it_is_and_said_by_its_class(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """``_fetch_site_questions`` used to crash on ``e.response.status_code``, and the site was then said to have failed with an ``AttributeError``: its cause was hidden. It raises the error it had."""
    etl = _etl(_Session(stackoverflow=_no_response), monkeypatch)
    etl.sites = ["stackoverflow"]

    with pytest.raises(requests.exceptions.HTTPError) as failed:
        etl._fetch_site_questions("stackoverflow")

    assert failed.value.response is None  # the premise: the error came without an answer
    assert (etl.api_metrics.failed_requests, etl.api_metrics.successful_requests) == (1, 0)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError) as raised:
            etl.extract()

    assert str(raised.value) == _nothing_read(1)  # no site answered: the run fails for it
    assert _site_lines(caplog) == ["Failed to fetch site 'stackoverflow': HTTPError"]
    assert _details(etl) == [("Site failed: stackoverflow", "HTTPError", {"site": "stackoverflow"})]
    assert not [record for record in caplog.records if "Rate limited" in record.getMessage()]  # no status came: nothing says it is a rate limit
    _says_nothing_of_it(caplog.text, str(raised.value), *(str(record.__dict__) for record in caplog.records))


def test_a_429_still_says_it_was_rate_limited_and_still_fails_the_site(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The path that has a response: its warning, its line and its detail are the ones of before, and the error is raised."""
    session = _Session(stackoverflow=_refusing("stackoverflow", status=429), serverfault=[_question(1, "Answered")])
    etl = _etl(session, monkeypatch)

    with caplog.at_level(logging.WARNING):
        questions = etl.extract()

    assert [question["title"] for question in questions] == ["Answered"]  # the run goes on with the site that answered
    assert _site_lines(caplog) == ["Failed to fetch site 'stackoverflow': HTTPError 429"]
    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING and record.getMessage().startswith("Rate limited")]
    assert warnings == ["Rate limited by Stack Exchange API"]
    assert _details(etl) == [("Site failed: stackoverflow", "HTTPError", {"site": "stackoverflow"})]
    assert (etl.api_metrics.successful_requests, etl.api_metrics.failed_requests) == (1, 1)
    _says_nothing_of_it(caplog.text, *(str(record.__dict__) for record in caplog.records))
