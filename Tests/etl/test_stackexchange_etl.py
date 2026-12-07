"""What the Stack Exchange ETL says of an error (T-410), what it does when no site answers (T-415), and the rules of T-431.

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

T-431. Stack Overflow is asked once per tag: the five tags travelled together in one request and
named no question. The site stays the unit: a request that fails ends it, and its other tags are not asked. A 429 gets the
rule of the aid portals (T-416): one wait when ``Retry-After`` names one of at most sixty seconds that the run has left of
its budget, then one request more; a second 429, a 429 without the header and one that asks for more fail the site. A 200
whose body is an error object fails the site too. ``main`` says what happened: a run the circuit breaker skipped, and the
sites that failed next to the ones that answered (T-432). Its logger is named with the path of its module.

T-489, at the end of the file. A site that fails is followed by the pause of two seconds as one that answers, and the
line of a site refused by an error status says what the error object of the API names itself: its id and its name,
never its message.

Every address here is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``). No request
leaves this file: the session of the ETL is replaced, and the folders of the ETL go to the isolated root that
``Tests/etl/conftest.py`` gives every test.
"""

import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, call

import pytest
import requests

from src.config.settings import get_settings
from src.etl.base import ETLError
from src.etl.expanded import stackexchange_etl
from src.etl.expanded.stackexchange_etl import StackExchangeETL
from src.utils.logging import StructuredFormatter

HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"
BASE = f"https://{HOST}/2.3"  # stands in for the API: the ETL builds the address it asks for from it
RUN_LOGGER = "src.etl.expanded.stackexchange_etl"  # the name ``main`` gives its logger: the path of its module, as a script of the cycle names it
SITES = ["stackoverflow", "serverfault"]  # two sites: one can fail while the other answers
THE_TAGS = ["python", "javascript", "java", "c#", "react"]  # the first five tags of the ETL: Stack Overflow is asked once for each (T-431)
ASKED = ["stackoverflow"] * len(THE_TAGS) + ["serverfault"]  # what the two sites are asked when both answer: Stack Overflow once per tag, the other once


@pytest.fixture(autouse=True)
def _no_real_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """No request leaves this file: the session of ``requests`` that a slipped double would have asked for real fails the test here."""

    def asked_for_real(*args: Any, **options: Any) -> None:
        raise AssertionError("a real request was about to be made")

    monkeypatch.setattr(requests.Session, "get", asked_for_real)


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
    assert session.asked == SITES  # each site once, as before T-431: Stack Overflow's first request failed, and a site with a failed request is asked no more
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
    assert refusing.asked == SITES  # each site was asked once and no more, as before T-431: the stage said its request gave up, and the base class started it no more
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
    assert refusing.asked == SITES  # each site once, as before T-431, and no more: an outage costs the ETL the seven requests it always did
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
    assert session.asked == ASKED  # Stack Overflow's five requests answered, and the other site's one failed
    assert _site_lines(caplog) == ["Failed to fetch site 'serverfault': HTTPError 503"]
    assert _details(etl) == [("Site failed: serverfault", "HTTPError", {"site": "serverfault"})]
    assert (etl.api_metrics.successful_requests, etl.api_metrics.failed_requests) == (5, 1)  # a count of requests: five answered for Stack Overflow
    _says_nothing_of_it(caplog.text, *(str(record.__dict__) for record in caplog.records))

    etl.run()  # through the base class, on the same session: nothing is raised

    summary, summary_text = _summary(etl)
    assert (summary["status"], summary["records_loaded"]) == ("ok", 1)
    assert [(entry["message"], entry["type"]) for entry in summary["errors_detail"]] == [("Site failed: serverfault", "HTTPError")]
    assert session.asked == ASKED * 2  # the first run asked Stack Overflow once per tag and the other site once, and this one the same
    _says_nothing_of_it(summary_text)


def test_a_site_that_answers_with_no_question_has_answered_and_the_run_is_empty_as_before(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """An answer with no question is an answer: no site failed, the stage returns an empty list, and the base class counts an empty run, as it did."""
    session = _Session(stackoverflow=[], serverfault=[])
    etl = _etl(session, monkeypatch)

    with caplog.at_level(logging.WARNING):
        assert etl.extract() == []

    assert session.asked == ASKED and _site_lines(caplog) == [] and _details(etl) == []
    assert (etl.api_metrics.successful_requests, etl.api_metrics.failed_requests) == (6, 0)  # six requests, six answers with no question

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


# --- Stack Overflow is asked once per tag (T-431) ---
#
# The five tags travelled together in one request, ``tagged=python;javascript;java;c#;react``, and the API answers the questions that have
# every tag it is asked for: Stack Overflow has no question with those five, and answered zero questions cycle after cycle. It is asked once
# per tag now, with the same parameters; the answers are merged, a question that came in two of them comes once, and the hundred most recent
# by activity stay. The counts are the production facts of 2026-12-07, read from the container with the parameters of the ETL and given in
# the brief of the wave: the five tags together name no question, two together name a hundred and each alone names a hundred. The questions
# are a world built here, so that those counts come out of it.

QUOTA = 300  # what the API allows a day without a key, as the brief of the wave says: the double counts down from it, one request at a time
OTHER_SITES = ["serverfault", "superuser", "askubuntu", "mathematics", "gaming", "softwareengineering"]  # the sites of the ETL Stack Overflow is not: asked once each, as before
# The hundred Stack Overflow keeps: the twenty questions that came in the answer of ``java`` and in that of ``c#``, the most recent of all, then the eighty most
# recent of the hundred that came in the answers of ``python`` and of ``javascript``.
THE_HUNDRED = list(range(319, 299, -1)) + list(range(99, 19, -1))
THE_WAIT = "Stack Exchange answered 429 to the request for %s: waiting %s s as it asks, then asking once more"  # the one line of a wait (T-431): the status and the seconds
NO_WAIT = "Stack Exchange answered 429 to the request for %s: not waiting the %s s it asks, %s s left of the %s s of waits a run makes"  # the one line of a wait the budget of the run cannot pay


def _raw(site: str, number: int, tags: list[str], activity: int) -> dict[str, Any]:
    """A raw question as the API hands it over, on ``site``. Its address is made up."""
    return {"question_id": number, "title": f"Question {number}", "link": f"https://{HOST}/questions/{number}", "tags": tags, "score": 1, "answer_count": 0, "creation_date": activity - 10, "last_activity_date": activity, "site": site}


def _answer(body: Any, status: int = 200, retry_after: str | None = None) -> requests.Response:
    """An answer of the API as ``requests`` holds it: the status, the header a 429 can come with, and the body.

    Its address is made up and carries the made-up key: the error ``raise_for_status`` raises repeats the whole of it.
    """
    answer = requests.Response()
    answer.status_code = status
    answer.reason = {200: "OK", 400: "Bad Request", 429: "Too Many Requests", 503: "Service Unavailable"}[status]
    answer.url = f"{BASE}/questions?site=stackoverflow&key={KEY}"
    answer._content = json.dumps(body).encode("utf-8")
    answer.headers["Content-Type"] = "application/json"
    if retry_after is not None:
        answer.headers["Retry-After"] = retry_after
    return answer


class _Api:
    """The API on the world of this file.

    A request asks for the questions of its site that have every tag it names, the most recent by activity first and at most ``pagesize``
    of them; a request without a tag asks for those of its site. Every answer says the quota left. ``asked`` keeps the site and the tags of
    every request.
    """

    def __init__(self) -> None:
        self.asked: list[tuple[str, str | None]] = []
        self.params: list[dict[str, Any]] = []  # the parameters of every request
        self.questions: list[dict[str, Any]] = []
        for number in range(100):  # python and javascript together, the most recent of all after the twenty of java and c#
            self.questions.append(_raw("stackoverflow", number, ["python", "javascript"], 1000 + number))
        for number in range(100, 200):
            self.questions.append(_raw("stackoverflow", number, ["python"], 200 + number - 100))
        for number in range(200, 300):
            self.questions.append(_raw("stackoverflow", number, ["javascript"], 300 + number - 200))
        for number in range(300, 320):  # java and c# together, the most recent of all
            self.questions.append(_raw("stackoverflow", number, ["java", "c#"], 1200 + number - 300))
        for number in range(320, 400):
            self.questions.append(_raw("stackoverflow", number, ["java"], 400 + number - 320))
        for number in range(400, 500):
            self.questions.append(_raw("stackoverflow", number, ["c#"], 500 + number - 400))
        for number in range(500, 600):
            self.questions.append(_raw("stackoverflow", number, ["react"], 600 + number - 500))
        for number in range(900, 1000):  # Server Fault: a hundred, none of them recent
            self.questions.append(_raw("serverfault", number, ["linux"], number))

    def page(self, site: str, tags: list[str], pagesize: int = 100) -> list[int]:
        """The ids of the questions a request for ``tags`` on ``site`` answers, the most recent first."""
        wanted = set(tags)
        matching = [question for question in self.questions if question["site"] == site and wanted <= set(question["tags"])]
        newest_first = sorted(matching, key=lambda question: question["last_activity_date"], reverse=True)
        return [question["question_id"] for question in newest_first[:pagesize]]

    def get(self, url: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> requests.Response:
        site, tagged = params["site"], params.get("tagged")
        self.asked.append((site, tagged))
        self.params.append(dict(params))
        ids = self.page(site, tagged.split(";") if tagged else [], params["pagesize"])
        items = [dict(question) for question in self.questions if question["question_id"] in ids]
        return _answer({"items": items, "quota_remaining": QUOTA - len(self.asked), "has_more": False})

    def close(self) -> None:
        return None


class _AnswersInTurn:
    """The session of the ETL: each request gets the next of its answers, an answer of the API or the error a callable raises; the last one stays.

    ``asked`` keeps the site and the tags of every request.
    """

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.asked: list[tuple[str, str | None]] = []

    def get(self, url: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        self.asked.append((params["site"], params.get("tagged")))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if callable(answer):
            raise answer()
        return answer

    def close(self) -> None:
        return None


def _asking_through(session: Any, monkeypatch: pytest.MonkeyPatch) -> type[StackExchangeETL]:
    """The class of the ETL, made to ask through ``session`` at every run: a run closes the session it used, and the next access would open a real one.

    ``main`` builds the class the module names, so it asks through the session too. Nobody waits.
    """
    monkeypatch.setattr(time, "sleep", MagicMock())  # neither the wait a 429 asks for, nor the pause after a site, nor the ones of the base class

    class Asking(StackExchangeETL):
        @property
        def http_session(self) -> Any:
            return session

    monkeypatch.setattr(stackexchange_etl, "StackExchangeETL", Asking)
    return Asking


def _an_etl(session: Any, monkeypatch: pytest.MonkeyPatch, **options: Any) -> StackExchangeETL:
    """The ETL asking through ``session``, with the made-up API and key."""
    etl = _asking_through(session, monkeypatch)(api_key=KEY, retry_delay=0, **options)
    etl.base_url = BASE
    return etl


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The lines at WARNING, in their order."""
    return [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]


def _main_lines(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """``(logger, message)`` of each line ``main`` writes of the run."""
    return [(record.name, record.getMessage()) for record in caplog.records if record.getMessage().startswith(("Starting Stack Exchange ETL", "ETL completed", "ETL skipped", "Records extracted", "Records transformed", "Records loaded", "Errors: ", "Duration: "))]


def _breaker_state() -> dict[str, Any]:
    """The state file of the breaker of the ETL, in the isolated root of the test."""
    return json.loads((Path(get_settings().project_root) / "data" / "stackexchange" / "circuit_breaker.json").read_text(encoding="utf-8"))


def test_the_facts_stack_overflow_is_asked_once_per_tag():
    """The production facts of 2026-12-07, on the double: the five tags together name no question, two together name a hundred, each alone names a hundred."""
    api = _Api()

    assert api.page("stackoverflow", THE_TAGS) == []
    assert len(api.page("stackoverflow", ["python", "javascript"])) == 100
    assert [len(api.page("stackoverflow", [tag])) for tag in THE_TAGS] == [100] * 5


def test_stack_overflow_is_asked_once_per_tag_and_each_other_site_once_with_the_same_parameters(monkeypatch: pytest.MonkeyPatch) -> None:
    """T-431 (4). Eleven requests a cycle: five for Stack Overflow, one for each of its first five tags, and one for each of the six other sites. The parameters are
    those of before, ``tagged`` apart."""
    api = _Api()
    etl = _an_etl(api, monkeypatch)  # the seven sites and the eight tags of the constructor
    assert etl.tags[:5] == THE_TAGS and etl.sites == ["stackoverflow"] + OTHER_SITES  # the premise

    questions = etl.extract()

    assert api.asked == [("stackoverflow", tag) for tag in THE_TAGS] + [(site, None) for site in OTHER_SITES]  # eleven requests
    assert len(questions) == 200  # a hundred of Stack Overflow and a hundred of Server Fault; the four other sites have none in the world of the double
    without_the_site_and_tag = [{key: value for key, value in params.items() if key not in ("site", "tagged")} for params in api.params]
    assert len(api.params) == 11 and all(params == without_the_site_and_tag[0] for params in without_the_site_and_tag)  # the same parameters, the site and ``tagged`` apart
    assert [params["tagged"] for params in api.params[:5]] == THE_TAGS and not any("tagged" in params for params in api.params[5:])  # a tag for Stack Overflow alone


def test_a_request_that_fails_ends_its_site_and_the_other_tags_of_stack_overflow_are_not_asked(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The site stays the unit, as before T-431: one failed request fails it, its line and its detail are the ones of before, and the requests
    of its other tags are not made against a site that is refusing. What the tags before it answered is not kept."""
    session = _AnswersInTurn(_answer({"items": [_question(1, "Answered")]}), _answer({}, 503), _answer({"items": []}))
    etl = _an_etl(session, monkeypatch, sites=["stackoverflow", "serverfault"], tags=["python", "javascript", "java"])

    with caplog.at_level(logging.WARNING):
        questions = etl.extract()

    assert questions == []  # the answer of the first tag is not kept; Server Fault answered with no question
    assert session.asked == [("stackoverflow", "python"), ("stackoverflow", "javascript"), ("serverfault", None)]  # ``java`` was not asked for
    assert _site_lines(caplog) == ["Failed to fetch site 'stackoverflow': HTTPError 503"]
    assert _details(etl) == [("Site failed: stackoverflow", "HTTPError", {"site": "stackoverflow"})]
    assert (etl.api_metrics.successful_requests, etl.api_metrics.failed_requests) == (2, 1)


def test_a_question_that_came_in_two_answers_comes_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """T-431 (4). The questions tagged ``java`` and ``c#`` come in the answer of ``java`` and in that of ``c#``: each is kept once, by its ``question_id``."""
    api = _Api()
    shared = set(api.page("stackoverflow", ["java"])) & set(api.page("stackoverflow", ["c#"]))
    assert len(shared) == 20  # the premise: twenty questions travel in two answers
    etl = _an_etl(api, monkeypatch, sites=["stackoverflow"])

    ids = [question["question_id"] for question in etl.extract()]

    assert len(ids) == len(set(ids)) == 100  # none comes twice
    assert shared <= set(ids)  # and the twenty are among the hundred kept


def test_the_hundred_most_recent_by_activity_stay(monkeypatch: pytest.MonkeyPatch) -> None:
    """T-431 (4). Five answers of a hundred hold three hundred and eighty different questions: the most recent by activity come first, and a hundred stay."""
    api = _Api()
    answers = [api.page("stackoverflow", [tag]) for tag in THE_TAGS]
    assert sum(len(answer) for answer in answers) == 500 and len({number for answer in answers for number in answer}) == 380  # the premise
    etl = _an_etl(api, monkeypatch, sites=["stackoverflow"])

    questions = etl.extract()

    assert [question["question_id"] for question in questions] == THE_HUNDRED
    activities = [question["last_activity_date"] for question in questions]
    assert activities == sorted(activities, reverse=True)


def test_a_200_whose_body_is_an_error_object_fails_the_site_and_its_line_says_the_error_id_and_the_error_name(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-431 (3). The body held an error object and no list of questions, and the site counted as one that answered with nothing. It fails now, and the line says
    the API's ``error_id`` and ``error_name``; its message, which can name an address, is said nowhere."""
    the_message = f"the site is throttled; see {BASE}/errors?key={KEY}"  # made up: it names the address and the key, as such a message can
    etl = _an_etl(_AnswersInTurn(_answer({"error_id": 502, "error_message": the_message, "error_name": "throttle_violation"})), monkeypatch, sites=["stackoverflow"], tags=["python"])

    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError) as failed:
            etl.extract()  # the only site failed: nothing was read

    assert str(failed.value) == _nothing_read(1)
    assert _site_lines(caplog) == ["Failed to fetch site 'stackoverflow': StackExchangeApiError: the API answered an error object (error_id 502, error_name throttle_violation)"]
    assert _details(etl) == [("Site failed: stackoverflow", "StackExchangeApiError", {"site": "stackoverflow"})]
    assert (etl.api_metrics.successful_requests, etl.api_metrics.failed_requests) == (0, 1)
    _says_nothing_of_it(caplog.text, str(failed.value), *(str(record.__dict__) for record in caplog.records))


def test_a_body_with_no_list_of_questions_and_no_error_said_fails_the_site_too(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    etl = _an_etl(_AnswersInTurn(_answer({"quota_remaining": 290})), monkeypatch, sites=["stackoverflow"], tags=["python"])

    with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError):
        etl.extract()

    assert _site_lines(caplog) == ["Failed to fetch site 'stackoverflow': StackExchangeApiError: the API answered a body that holds no list of questions"]
    assert (etl.api_metrics.successful_requests, etl.api_metrics.failed_requests) == (0, 1)


def test_the_quota_of_the_last_answer_is_said_in_one_line_a_run(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-431 (4). No arithmetic of the quota: the number the last answer names, once."""
    etl = _an_etl(_Api(), monkeypatch)

    with caplog.at_level(logging.INFO):
        etl.extract()

    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("Stack Exchange API quota remaining")] == [f"Stack Exchange API quota remaining: {QUOTA - 11}"]


# --- A 429 gets the rule of the aid portals (T-431, the rule of T-416) ---
#
# One wait per request, only when ``Retry-After`` names a wait of at most sixty seconds and the run has that long left of a budget of three hundred;
# then one request more, and a second 429 fails the site. A 429 without the header, or with one that asks for more, fails the site at once, as before.


def test_a_429_that_names_a_wait_is_waited_once_and_the_request_is_made_once_more(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    session = _AnswersInTurn(_answer({}, 429, retry_after="30"), _answer({"items": [_question(1, "Answered")]}))
    etl = _an_etl(session, monkeypatch, sites=["stackoverflow"], tags=["python"])

    with caplog.at_level(logging.WARNING):
        questions = etl.extract()

    assert [question["title"] for question in questions] == ["Answered"]
    assert session.asked == [("stackoverflow", "python")] * 2
    assert time.sleep.call_args_list == [call(30), call(2)]  # the wait it asked for, then the pause the ETL takes after a site answers
    assert _warnings(caplog) == [THE_WAIT % ("site 'stackoverflow', tag 'python'", 30)]
    assert (etl.api_metrics.successful_requests, etl.api_metrics.failed_requests) == (1, 0)
    _says_nothing_of_it(caplog.text, *(str(record.__dict__) for record in caplog.records))


def test_a_429_that_asks_for_no_wait_gets_the_request_made_once_more_at_once(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """``Retry-After: 0``: the API says to come back at once. Nothing is waited, and one line says so, as for any wait."""
    session = _AnswersInTurn(_answer({}, 429, retry_after="0"), _answer({"items": [_question(1, "Answered")]}))
    etl = _an_etl(session, monkeypatch, sites=["stackoverflow"], tags=["python"])

    with caplog.at_level(logging.WARNING):
        assert [question["title"] for question in etl.extract()] == ["Answered"]

    assert session.asked == [("stackoverflow", "python")] * 2
    assert time.sleep.call_args_list == [call(2)]  # nothing waited: only the pause after the site answered
    assert _warnings(caplog) == [THE_WAIT % ("site 'stackoverflow', tag 'python'", 0)]


def test_a_second_429_after_the_wait_fails_the_site(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    session = _AnswersInTurn(_answer({}, 429, retry_after="30"), _answer({}, 429, retry_after="30"))
    etl = _an_etl(session, monkeypatch, sites=["stackoverflow"], tags=["python"])

    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError) as failed:
            etl.extract()  # the only site failed: nothing was read

    assert str(failed.value) == _nothing_read(1)
    assert session.asked == [("stackoverflow", "python")] * 2
    assert time.sleep.call_args_list == [call(30), call(2)]  # the wait it asked for, then the pause after the site, which failed (T-489)
    assert _warnings(caplog) == [THE_WAIT % ("site 'stackoverflow', tag 'python'", 30), "Rate limited by Stack Exchange API"]
    assert _site_lines(caplog) == ["Failed to fetch site 'stackoverflow': HTTPError 429"]
    assert (etl.api_metrics.successful_requests, etl.api_metrics.failed_requests) == (0, 1)


def test_a_429_that_asks_for_more_than_a_minute_is_the_refusal_and_nothing_is_waited(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """As before the rule: the request is made once, nothing is waited for what it asks, and the site fails with its line."""
    session = _AnswersInTurn(_answer({}, 429, retry_after="3600"))
    etl = _an_etl(session, monkeypatch, sites=["stackoverflow"], tags=["python"])

    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError) as failed:
            etl.extract()

    assert str(failed.value) == _nothing_read(1)
    assert session.asked == [("stackoverflow", "python")]
    assert time.sleep.call_args_list == [call(2)]  # nothing for what it asked: only the pause after the site, which failed (T-489)
    assert _warnings(caplog) == ["Rate limited by Stack Exchange API"]
    assert _site_lines(caplog) == ["Failed to fetch site 'stackoverflow': HTTPError 429"]


def test_a_wait_the_run_has_no_seconds_left_for_is_the_refusal_and_never_a_shorter_wait(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The budget is one a run, across its requests: forty of sixty seconds waited for Stack Overflow, and thirty asked for Server Fault with twenty left.
    Nothing is waited for it, twenty not: the site is refused, and one line says the seconds asked and the seconds left."""
    monkeypatch.setattr(stackexchange_etl, "WAIT_BUDGET_SECONDS", 60)
    session = _AnswersInTurn(_answer({}, 429, retry_after="40"), _answer({"items": [_question(1, "First")]}), _answer({}, 429, retry_after="30"), _answer({"items": [_question(2, "Second")]}))
    etl = _an_etl(session, monkeypatch, sites=SITES, tags=["python"])
    etl.on_run_start()  # the budget of the run, on the sixty of the test

    with caplog.at_level(logging.WARNING):
        questions = etl.extract()

    assert [question["title"] for question in questions] == ["First"]
    assert session.asked == [("stackoverflow", "python")] * 2 + [("serverfault", None)]
    assert time.sleep.call_args_list == [call(40), call(2), call(2)]  # the forty asked for Stack Overflow, the pause after it, which answered; nothing for Server Fault, and the pause after it, which failed (T-489)
    assert _warnings(caplog) == [THE_WAIT % ("site 'stackoverflow', tag 'python'", 40), NO_WAIT % ("site 'serverfault'", 30, 20, 60), "Rate limited by Stack Exchange API"]
    assert _site_lines(caplog) == ["Failed to fetch site 'serverfault': HTTPError 429"]
    _says_nothing_of_it(caplog.text, *(str(record.__dict__) for record in caplog.records))


def test_the_budget_is_whole_again_at_the_start_of_each_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Repaid in ``on_run_start``, the hook ``BaseETL.run()`` calls first (T-448): a second run on the same instance waits its forty too."""
    monkeypatch.setattr(stackexchange_etl, "WAIT_BUDGET_SECONDS", 60)
    session = _AnswersInTurn(*([_answer({}, 429, retry_after="40"), _answer({"items": [_question(1, "Answered")]})] * 2))
    etl = _an_etl(session, monkeypatch, sites=["stackoverflow"], tags=["python"])

    assert etl.run().records_loaded == 1  # a run that waited forty of the sixty seconds
    assert etl.wait_seconds_left == 20
    assert etl.run().records_loaded == 1  # the next run waits its forty: the budget was whole at its start

    assert [wait.args[0] for wait in time.sleep.call_args_list] == [40, 2, 40, 2]


# --- What ``main`` says of the run (T-431 and T-432), and under which name ---


def test_main_says_the_run_was_skipped_when_the_circuit_breaker_is_open(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-431 (2). After five failed runs in a row the base class skips the run, and exit 0 stays; ``main`` wrote «ETL completed successfully» under it."""
    asking = _asking_through(_Api(), monkeypatch)
    for _ in range(asking().circuit_breaker.failure_threshold):
        asking().circuit_breaker.record_failure()  # each breaker reads the state file of the one before, in the isolated root of the test
    assert _breaker_state()["is_open"] is True  # the premise

    with caplog.at_level(logging.INFO):
        assert stackexchange_etl.main() is None  # exit 0 stays: an open breaker skipping a run is exit 0 by design

    lines = [message for _, message in _main_lines(caplog)]
    assert len(lines) == 2 and lines[0] == "Starting Stack Exchange ETL"
    assert re.fullmatch(r"ETL skipped: the circuit breaker of 'stackexchange' is open \(recovery at .+\); no site was asked and nothing was saved", lines[1]), lines
    saved = (Path(get_settings().project_root) / "data" / "stackexchange" / "output").glob("stackexchange*.json")
    assert not list(saved)  # nothing was saved


def test_main_names_the_sites_that_failed_next_to_the_ones_that_answered(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-432, its first part. A site fails beside six that answer: the run goes on, and the line of ``main`` said «completed successfully». It says how many
    sites failed and which. The breaker counts the run neither as a success nor as a failure, as before: that is the second part, not decided."""
    dead = "superuser"

    class _WithADeadSite(_Api):
        def get(self, url: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> requests.Response:
            if params["site"] == dead:
                self.asked.append((dead, params.get("tagged")))
                return _answer({"error_id": 500, "error_message": "made up", "error_name": "internal_error"}, 503)
            return super().get(url, params, timeout)

    asking = _asking_through(_WithADeadSite(), monkeypatch)

    with caplog.at_level(logging.INFO):
        stackexchange_etl.main()

    lines = [message for _, message in _main_lines(caplog)]
    # Not ``Records transformed`` nor ``Records loaded``: the questions of the double look alike (a title apart by its number, and no body), and the
    # deduplication of the base class keeps nine of the two hundred. None of them fails in ``transform``, which is what is asserted here.
    assert not [record.getMessage() for record in caplog.records if record.getMessage().startswith("Failed to transform question")]
    assert lines[:3] == ["Starting Stack Exchange ETL", "ETL completed with errors: 1 of 7 sites failed: superuser", "Records extracted: 200"]
    assert "Errors: 1" in lines and not [message for message in lines if message.startswith("ETL completed successfully")]
    assert asking().circuit_breaker.state.failure_count == 0  # as before: the run counts for the breaker neither way


def test_main_writes_under_the_name_of_its_module(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The script is run by its path, so ``__name__`` would be ``__main__``: it names its logger with the path of its module (T-388), as ``test_etl_logger_names`` pins."""
    _asking_through(_Api(), monkeypatch)

    with caplog.at_level(logging.INFO):
        stackexchange_etl.main()

    assert _main_lines(caplog) and {name for name, _ in _main_lines(caplog)} == {RUN_LOGGER}
    assert RUN_LOGGER == "src.etl.expanded.stackexchange_etl"


# --- A site that fails is followed by the pause too, and the line of an error status says what the API's error object names itself (T-489) ---
#
# On 2026-12-07 at 17:56:39 CET, in the first cycle of a deploy, Stack Overflow, Server Fault and Super User answered 400 and the four sites after
# them 429, each request 30 to 160 ms after the one before: a site that failed was followed by no pause, and the line of each site said the
# status alone. An hour later the API answered 200 to both shapes of request, with 240 of its 300 requests of the day left.


def test_a_site_that_fails_is_followed_by_the_same_pause_as_one_that_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """T-489 (1). The pause of two seconds came after a site that answered alone: the next request followed a refusal at once."""
    order: list[str] = []
    session = _Session(stackoverflow=_refusing("stackoverflow"), serverfault=[_question(3, "Third")])
    ask = session.get

    def asking(url: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        order.append(f"ask {params['site']}")
        return ask(url, params, timeout)

    etl = _etl(session, monkeypatch)
    monkeypatch.setattr(session, "get", asking)
    monkeypatch.setattr(time, "sleep", MagicMock(side_effect=lambda seconds: order.append(f"pause {seconds}")))  # nobody waits: each pause leaves its mark

    etl.extract()

    assert order == ["ask stackoverflow", "pause 2", "ask serverfault", "pause 2"]


def _error_of(answer: requests.Response) -> requests.exceptions.HTTPError:
    """The error ``raise_for_status`` raises for ``answer``."""
    with pytest.raises(requests.exceptions.HTTPError) as raised:
        answer.raise_for_status()
    return raised.value


def _raw_answer(status: int, raw: bytes) -> requests.Response:
    """An answer of ``status`` whose body is ``raw``, not the JSON ``_answer`` writes. Its address is made up and carries the made-up key."""
    answer = requests.Response()
    answer.status_code = status
    answer.reason = "Bad Request"
    answer.url = f"{BASE}/questions?site=serverfault&key={KEY}"
    answer._content = raw
    return answer


@pytest.mark.parametrize(("status", "number", "name"), [(400, 502, "throttle_violation"), (429, 629, "too_many_requests")])
def test_the_line_of_a_site_refused_by_an_error_status_says_what_the_error_object_names_itself_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, status: int, number: int, name: str) -> None:
    """T-489 (2). The answer of an error status can carry the error object of the API: of it the id and the name are said, as the line of an error object
    with a status of 200 says them (T-431); its message, which can name an address, is said nowhere."""
    the_message = f"the site is throttled; see {BASE}/errors?key={KEY}"  # made up: it names the address and the key, as such a message can
    body = {"error_id": number, "error_message": the_message, "error_name": name}
    etl = _an_etl(_AnswersInTurn(lambda: _error_of(_answer(body, status))), monkeypatch, sites=["serverfault"])

    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError) as failed:
            etl.extract()  # the only site failed: nothing was read

    assert str(failed.value) == _nothing_read(1)
    assert _site_lines(caplog) == [f"Failed to fetch site 'serverfault': HTTPError {status} (error_id {number}, error_name {name})"]
    _says_nothing_of_it(caplog.text, str(failed.value), *(str(record.__dict__) for record in caplog.records))


def test_a_site_whose_connection_dies_says_its_class_and_nothing_more(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-489 (2). A request that dies before an answer carries none: there is no error object to read, and the line says the class alone."""

    def dying() -> requests.exceptions.ConnectionError:
        raise requests.exceptions.ConnectionError(f"the connection to {HOST} was refused for {BASE}/questions?key={KEY}")  # made up, as such a message

    etl = _etl(_Session(stackoverflow=dying, serverfault=[_question(3, "Third")]), monkeypatch)

    with caplog.at_level(logging.WARNING):
        questions = etl.extract()

    assert [question["title"] for question in questions] == ["Third"]  # the site after it was asked, and answered
    assert _site_lines(caplog) == ["Failed to fetch site 'stackoverflow': ConnectionError"]
    _says_nothing_of_it(caplog.text, *(str(record.__dict__) for record in caplog.records))


@pytest.mark.parametrize(
    ("raw", "said"),
    [
        pytest.param(b"<html><body>Bad Request</body></html>", "HTTPError 400", id="the front of the API answered, not the API"),
        pytest.param(b"{}", "HTTPError 400", id="an empty object"),
        pytest.param(json.dumps({"error_id": "502", "error_name": "throttle_violation"}).encode(), "HTTPError 400 (error_name throttle_violation)", id="an id that is not a number"),
        pytest.param(json.dumps({"error_id": 502, "error_name": f"see {BASE}/errors?key={KEY}"}).encode(), "HTTPError 400 (error_id 502)", id="a name that is not what the API writes"),
        pytest.param(json.dumps({"error_id": f"see {BASE}/errors?key={KEY}", "error_name": "throttle_violation"}).encode(), "HTTPError 400 (error_name throttle_violation)", id="an id that is not what the API writes"),
        pytest.param(json.dumps({"error_message": "Violation of quota"}).encode(), "HTTPError 400", id="a message alone"),
        pytest.param(b"", "HTTPError 400", id="no body"),
    ],
)
def test_nothing_is_added_to_the_line_of_a_site_when_the_body_is_not_the_error_object_of_the_api(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, raw: bytes, said: str) -> None:
    """T-489 (2). The id is said when it is a number and the name when it is what the API writes; any other body names nothing."""
    etl = _an_etl(_AnswersInTurn(lambda: _error_of(_raw_answer(400, raw))), monkeypatch, sites=["serverfault"])

    with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError) as failed:
        etl.extract()

    assert _site_lines(caplog) == [f"Failed to fetch site 'serverfault': {said}"]
    _says_nothing_of_it(caplog.text, str(failed.value), *(str(record.__dict__) for record in caplog.records))
