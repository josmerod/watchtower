"""Tests for the shared plumbing of the per-portal aid ETLs (T-142).

Fixture-based only: no network, no real ``data/`` (the project root is sent to tmp_path).
"""

import inspect
import json
import logging
import os
import sys
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests
from requests.structures import CaseInsensitiveDict

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.config.settings import get_settings
from src.etl import circuit_breaker as breaker_module  # for the name of the logger of the module of the breaker: read off it, never typed (T-491)
from src.etl import spanish_public_aid
from src.etl.previous_file import ENDS_HERE
from src.etl.spanish_public_aid import _portal_base
from src.etl.spanish_public_aid._portal_base import (
    PortalAidETL,
    PortalRefusedError,
    PortalUnavailableError,
    bdns_call_record,
    bdns_call_status,
    bdns_concessions_page,
    bdns_enrich_calls,
    bdns_grant_record,
    bdns_organ_ids,
    bdns_page_params,
    bdns_public_url,
    parse_spanish_amount,
    run_portal,
    sort_aids,
    stable_id,
)
from src.exceptions.etl import ETLError
from src.models.spanish_public_aid import BDNS_ATTRIBUTION, AidKind, AidTerritory, PortalAidModel

FIXTURES_DIR = Path(__file__).parent / "fixtures"
ADDRESS = "https://example.invalid/list"  # made up: no request leaves this file
# The logger of the fake portal is read off its instance (``etl.logger.name``, T-491): the base class names it, and a run writes under that one name, the timer too (T-447)
THE_LONGEST_WAIT = 60  # the longest wait this reader makes on a 429 (T-416), by number: the knob of the module is read against it
REFUSED = "HTTP 429, the site refuses automated reads"  # what the refusal of a 429 says, as before
WAIT_LINE = f"Attempt 1/{_portal_base.PORTAL_ATTEMPTS} got HTTP 429: waiting %s s as the portal asks, then asking once more"  # the one line of a wait: the status and the seconds
THE_WAIT_BUDGET = 300  # the seconds of waits a run makes at most (T-416), by number: the knob of the module is read against it
NO_WAIT_LINE = f"Attempt 1/{_portal_base.PORTAL_ATTEMPTS} got HTTP 429: not waiting the %s s the portal asks, %s s left of the %s s of waits a run makes"  # the one line of a wait the budget of the run cannot pay: the status and the seconds
TOO_LONG_NO_WAIT_LINE = f"Attempt 1/{_portal_base.PORTAL_ATTEMPTS} got HTTP 429: not waiting the %s s the portal asks, longer than the %s s this reader waits at most"  # the one line of a wait past the longest this reader makes (T-447): the status and both seconds


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch) -> list:
    """The wait a 429 asks for goes through ``_sleep``, a name of the module looked up when the call is made (T-416): doubled here, so that
    no test ever waits. The list holds what each wait asked for, in seconds; a test that expects a wait reads it."""
    slept: list = []
    monkeypatch.setattr(_portal_base, "_sleep", slept.append, raising=False)
    return slept


def _said_loudly(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str, str]]:
    """``(level, logger, message)`` of each line at WARNING or above that the test captured."""
    return [(record.levelname, record.name, record.getMessage()) for record in caplog.records if record.levelno >= logging.WARNING]


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


class FakePortal(PortalAidETL):
    """Smallest concrete portal: records come from a list set by the test."""

    portal = "fake"
    file_stem = "spanish_public_aid_fake"
    territory = AidTerritory.ESPANA
    source_name = "Fake portal"

    def __init__(self):
        super().__init__()
        self.request_delay_seconds = 0
        self.extracted: list[dict] = []

    def extract(self) -> list[dict]:
        return self.extracted


def _call(call_id: str, deadline: str | None = None, registered: str | None = None) -> dict:
    return {"id": call_id, "kind": "convocatoria", "territory": "espana", "title": f"Call {call_id}", "source_name": "Fake portal", "deadline_date": deadline, "registered_date": registered}


def _grant(grant_id: str, day: str) -> dict:
    return {"id": grant_id, "kind": "concesion", "territory": "espana", "title": f"Grant {grant_id}", "source_name": "Fake portal", "concession_date": day, "amount": 10.0, "beneficiary": "X"}


def _response(status: int, retry_after: str | None = None) -> Mock:
    """A doubled answer. ``retry_after`` is the text of its ``Retry-After`` header, when it has one; the headers are read as ``requests`` reads them, whatever their case."""
    response = Mock(spec=requests.Response)
    response.status_code = status
    response.headers = CaseInsensitiveDict({"Retry-After": retry_after} if retry_after is not None else {})
    return response


class TestHelpers:
    def test_parse_spanish_amount(self):
        assert parse_spanish_amount("20.000,00") == 20000.0
        assert parse_spanish_amount("250.000,00 €") == 250000.0
        assert parse_spanish_amount("1.234") == 1234.0
        assert parse_spanish_amount("350") == 350.0
        assert parse_spanish_amount("7765.97") == 7765.97
        assert parse_spanish_amount(623.54) == 623.54
        assert parse_spanish_amount("") is None
        assert parse_spanish_amount(None) is None
        assert parse_spanish_amount("abc") is None
        assert parse_spanish_amount(True) is None

    def test_stable_id_is_deterministic_and_distinct(self):
        assert stable_id("x", "a", 1) == stable_id("x", "a", 1)
        assert stable_id("x", "a", 1) != stable_id("x", "a", 2)
        assert stable_id("x", None) == stable_id("x", "")

    def test_bdns_public_url(self):
        assert bdns_public_url("926783").endswith("/convocatorias/926783")
        assert bdns_public_url("") is None
        assert bdns_public_url(None) is None

    def test_bdns_page_params(self):
        params = bdns_page_params(vpd="L462508", tipo_administracion="L", organos=[2308])
        assert params == {"page": 0, "pageSize": 50, "order": "fechaRecepcion", "direccion": "desc", "vpd": "L462508", "tipoAdministracion": "L", "organos": "2308"}  # codespell:ignore direccion

    def test_sort_aids_calls_first_then_grants_newest_first(self):
        models = [
            PortalAidModel.model_validate(_grant("g-old", "2026-01-01")),
            PortalAidModel.model_validate(_call("c-soon", deadline="2026-12-05")),
            PortalAidModel.model_validate(_grant("g-new", "2026-11-01")),
            PortalAidModel.model_validate(_call("c-later", deadline="2026-12-31")),
            PortalAidModel.model_validate(_call("c-undated", registered="2026-10-01")),
        ]
        assert [m.id for m in sort_aids(models)] == ["c-later", "c-soon", "c-undated", "g-new", "g-old"]


class TestPoliteGet:
    def test_client_error_is_a_refusal_and_is_never_retried(self):
        etl = FakePortal()
        for status in (403, 404, 429):  # a 429 that names no wait; one that does is waited for, once (T-416, below)
            etl.session = Mock()
            etl.session.get.return_value = _response(status)
            with pytest.raises(PortalRefusedError):
                etl.get("https://portal.example/x")
            assert etl.session.get.call_count == 1

    def test_refusal_is_an_etl_error(self):
        assert issubclass(PortalRefusedError, ETLError)

    def test_server_error_gets_one_more_attempt(self):
        etl = FakePortal()
        etl.session = Mock()
        ok = _response(200)
        etl.session.get.side_effect = [_response(503), ok]
        assert etl.get("https://portal.example/x") is ok
        assert etl.session.get.call_count == 2

    def test_server_error_twice_is_unavailable(self):
        etl = FakePortal()
        etl.session = Mock()
        etl.session.get.side_effect = [_response(500), _response(502)]
        with pytest.raises(PortalUnavailableError):
            etl.get("https://portal.example/x")
        assert etl.session.get.call_count == 2

    def test_network_error_twice_is_unavailable(self):
        etl = FakePortal()
        etl.session = Mock()
        etl.session.get.side_effect = requests.ConnectionError("boom")
        with pytest.raises(PortalUnavailableError):
            etl.get("https://portal.example/x")
        assert etl.session.get.call_count == 2

    def test_identifying_user_agent_and_delay_between_requests(self):
        etl = FakePortal()
        sent_headers = dict(etl.session.headers)
        etl.session = Mock()
        etl.session.get.return_value = _response(200)
        etl.get("https://portal.example/x")
        etl.get("https://portal.example/y")
        assert etl.session.get.call_args.kwargs["headers"] == {}
        assert sent_headers["User-Agent"] == _portal_base.PORTAL_USER_AGENT
        assert "Watchtower" in sent_headers["User-Agent"]
        assert _portal_base.PORTAL_REQUEST_DELAY_SECONDS >= 1.0

    def test_non_json_is_unavailable(self):
        etl = FakePortal()
        response = _response(200)
        response.json.side_effect = ValueError("no json")
        with patch.object(etl, "get", return_value=response), pytest.raises(PortalUnavailableError):
            etl.get_json("https://portal.example/x")

    # --- A 429 that says how long to wait gets that wait, once (T-416) ---

    def test_a_429_that_names_a_wait_is_waited_once_and_then_answered(self, _no_wait):
        etl = FakePortal()
        etl.session = Mock()
        ok = _response(200)
        etl.session.get.side_effect = [_response(429, retry_after="7"), ok]

        assert etl.get(ADDRESS) is ok  # the answer of the request after the wait

        assert etl.session.get.call_count == 2
        assert _no_wait == [7]

    def test_a_429_whose_wait_is_an_http_date_is_waited_the_seconds_until_it(self, monkeypatch, _no_wait):
        monkeypatch.setattr(_portal_base, "datetime", _Frozen)  # the clock reads 2026-12-02 09:30:00 UTC
        etl = FakePortal()
        etl.session = Mock()
        ok = _response(200)
        etl.session.get.side_effect = [_response(429, retry_after="Wed, 02 Dec 2026 09:30:05 GMT"), ok]

        assert etl.get(ADDRESS) is ok
        assert _no_wait == [5]

    def test_the_longest_wait_is_sixty_seconds(self):
        assert _portal_base.PORTAL_RETRY_AFTER_MAX_SECONDS == THE_LONGEST_WAIT

    @pytest.mark.parametrize("asked_for", ["900", "61"], ids=["900-seconds", "one-more-than-the-longest"])
    def test_a_wait_past_the_longest_is_a_refusal_at_once_and_nothing_is_waited(self, asked_for, _no_wait):
        """A wait past the maximum is neither waited nor cut to it: the portal is refused at once, as before T-416, for asking before it said would be asking against what it said."""
        etl = FakePortal()
        etl.session = Mock()
        etl.session.get.return_value = _response(429, retry_after=asked_for)
        with pytest.raises(PortalRefusedError) as refused:
            etl.get(ADDRESS)
        assert str(refused.value) == REFUSED
        assert etl.session.get.call_count == 1
        assert _no_wait == []

    @pytest.mark.parametrize("asked_for", ["900", "61"], ids=["900-seconds", "one-more-than-the-longest"])
    def test_a_wait_past_the_longest_is_said_in_one_line_with_both_seconds(self, asked_for, caplog, _no_wait):
        """T-447. The refusal says the status alone, and nothing said why no wait came: the portal asked for longer than this reader ever waits. One line at WARNING says it before the refusal, with the seconds the portal asked and the longest this reader waits, as the line of the budget does: the status and the seconds, never the address."""
        etl = FakePortal()
        etl.session = Mock()
        etl.session.get.return_value = _response(429, retry_after=asked_for)
        etl.session.get.return_value.url = ADDRESS  # the answer carries the address that was asked for, as a real one does

        with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(PortalRefusedError) as refused:
            etl.get(ADDRESS)

        assert str(refused.value) == REFUSED
        assert etl.session.get.call_count == 1
        assert _no_wait == []
        assert _said_loudly(caplog) == [("WARNING", etl.logger.name, TOO_LONG_NO_WAIT_LINE % (int(asked_for), THE_LONGEST_WAIT))]  # one line, saying the status and both seconds
        assert ADDRESS not in caplog.text

    def test_a_wait_of_the_longest_is_waited(self, _no_wait):
        etl = FakePortal()
        etl.session = Mock()
        ok = _response(200)
        etl.session.get.side_effect = [_response(429, retry_after=str(THE_LONGEST_WAIT)), ok]

        assert etl.get(ADDRESS) is ok
        assert _no_wait == [THE_LONGEST_WAIT]

    def test_a_429_without_the_header_is_a_refusal_and_nothing_is_waited(self, _no_wait):
        etl = FakePortal()
        etl.session = Mock()
        etl.session.get.return_value = _response(429)
        with pytest.raises(PortalRefusedError) as refused:
            etl.get(ADDRESS)
        assert str(refused.value) == REFUSED
        assert etl.session.get.call_count == 1
        assert _no_wait == []

    def test_a_second_429_after_the_wait_is_the_refusal(self, caplog, _no_wait):
        """After the one wait an answer is an answer: a second 429 raises as before."""
        etl = FakePortal()
        etl.session = Mock()
        etl.session.get.return_value = _response(429, retry_after="7")
        with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(PortalRefusedError) as refused:
            etl.get(ADDRESS)
        assert str(refused.value) == REFUSED
        assert etl.session.get.call_count == 2
        assert _no_wait == [7]
        assert _said_loudly(caplog) == [("WARNING", etl.logger.name, WAIT_LINE % 7)]  # one line, saying the status and the seconds, at WARNING on the logger of the portal

    def test_there_is_one_wait_in_a_get_whatever_comes_after_it(self, _no_wait):
        """A 429, then a 5xx after the wait, and the attempt the 5xx gets meets the 429 again: nothing more is waited, and the refusal is raised there."""
        etl = FakePortal()
        etl.session = Mock()
        etl.session.get.side_effect = [_response(429, retry_after="7"), _response(503), _response(429, retry_after="7")]
        with pytest.raises(PortalRefusedError):
            etl.get(ADDRESS)
        assert etl.session.get.call_count == 3
        assert _no_wait == [7]

    def test_a_network_error_after_the_wait_keeps_its_one_more_attempt(self, caplog, _no_wait):
        """What stays: a network error gets one attempt more, and its line is the one of before."""
        etl = FakePortal()
        etl.session = Mock()
        ok = _response(200)
        etl.session.get.side_effect = [_response(429, retry_after="7"), requests.ConnectionError("dropped"), ok]
        with caplog.at_level(logging.WARNING, logger=etl.logger.name):
            assert etl.get(ADDRESS) is ok
        assert etl.session.get.call_count == 3
        assert _no_wait == [7]
        assert _said_loudly(caplog) == [("WARNING", etl.logger.name, WAIT_LINE % 7), ("WARNING", etl.logger.name, "Attempt 1/2 failed: ConnectionError")]

    def test_a_403_with_the_header_is_a_refusal_and_nothing_is_waited(self, _no_wait):
        """What stays: a 403 is never asked again, whatever headers it comes with."""
        etl = FakePortal()
        etl.session = Mock()
        etl.session.get.return_value = _response(403, retry_after="7")
        with pytest.raises(PortalRefusedError) as refused:
            etl.get(ADDRESS)
        assert str(refused.value) == "HTTP 403, the site refuses automated reads"
        assert etl.session.get.call_count == 1
        assert _no_wait == []

    def test_a_503_with_the_header_gets_its_one_attempt_more_and_no_wait(self, caplog, _no_wait):
        """What stays: a 5xx gets one attempt more after the polite delay, with the line of before. The header is read on a 429 alone."""
        etl = FakePortal()
        etl.session = Mock()
        ok = _response(200)
        etl.session.get.side_effect = [_response(503, retry_after="7"), ok]
        with caplog.at_level(logging.WARNING, logger=etl.logger.name):
            assert etl.get(ADDRESS) is ok
        assert etl.session.get.call_count == 2
        assert _no_wait == []
        assert _said_loudly(caplog) == [("WARNING", etl.logger.name, "Attempt 1/2 got HTTP 503")]


class AskingPortal(FakePortal):
    """A portal that asks for its records, as the eight do: ``requests`` requests in ``extract``, answered by the session the test sets."""

    requests = 1

    def extract(self) -> list[dict]:
        for _ in range(self.requests):
            self.get(ADDRESS)
        return self.extracted


class TestARateLimitedRun:
    """T-416 at the scale of a run: the wait lets a run succeed that failed before, and a portal that refuses twice ends the run as before."""

    def test_a_run_that_is_answered_after_the_wait_succeeds(self, _no_wait):
        etl = AskingPortal()
        etl.extracted = [_call("new")]
        ok = _response(200)
        etl.session = Mock()
        etl.session.get.side_effect = [_response(429, retry_after="7"), ok]

        assert run_portal(etl) == 0

        assert _no_wait == [7]
        assert [item["id"] for item in json.loads(etl.latest_file.read_text(encoding="utf-8"))["items"]] == ["new"]

    def test_a_run_refused_after_the_wait_exits_one_and_keeps_the_previous_file(self, _no_wait):
        etl = AskingPortal()
        etl.load(etl.transform([_call("old")]))  # the file of the run before
        before = etl.latest_file.read_text(encoding="utf-8")
        etl.session = Mock()
        etl.session.get.return_value = _response(429, retry_after="7")

        assert run_portal(etl) == 1

        assert etl.latest_file.read_text(encoding="utf-8") == before
        assert etl.session.get.call_count == 2
        assert _no_wait == [7]

    def test_a_run_asked_to_wait_past_the_longest_exits_one_and_keeps_the_previous_file(self, caplog, _no_wait):
        """T-447. A portal that asks for a longer wait than this reader ever makes is refused as before: the run exits 1 and the previous file is kept. One line at WARNING says both seconds before the lines of the failure."""
        etl = AskingPortal()
        etl.load(etl.transform([_call("old")]))  # the file of the run before
        before = etl.latest_file.read_text(encoding="utf-8")
        etl.session = Mock()
        etl.session.get.return_value = _response(429, retry_after="900")

        with caplog.at_level(logging.WARNING, logger=etl.logger.name):
            assert run_portal(etl) == 1

        assert etl.latest_file.read_text(encoding="utf-8") == before
        assert etl.session.get.call_count == 1  # refused at once: nothing is waited and the portal is not asked again
        assert _no_wait == []
        said = [line for line in _said_loudly(caplog) if line[1] == etl.logger.name]  # the lines of the portal alone: the logger of performance says its own
        refused = f"PortalRefusedError: {REFUSED}"
        assert said == [  # the seconds first, then the two lines of the failure (the stage and the wrapper), as for every refusal since T-423
            ("WARNING", etl.logger.name, TOO_LONG_NO_WAIT_LINE % (900, THE_LONGEST_WAIT)),
            ("ERROR", etl.logger.name, f"extract failed after 1 attempt: {refused}"),
            ("ERROR", etl.logger.name, f"fake failed: ETLError: ETL process 'spanish_public_aid_fake' failed: {refused}"),
        ]
        assert ADDRESS not in caplog.text


class TestTheWaitBudget:
    """T-416. The waits of a run add up to at most ``PORTAL_WAIT_BUDGET_SECONDS``, one budget counted across every request of the run: a portal that
    answers 429 to each holds the run that long and then fails as a refusal, and never runs into the limit the orchestrator gives a script."""

    @pytest.fixture
    def small_budget(self, monkeypatch) -> int:
        """A budget of a hundred seconds for a test: one request waits sixty at most, so two of them cannot spend the three hundred of a run."""
        budget = 100
        monkeypatch.setattr(_portal_base, "PORTAL_WAIT_BUDGET_SECONDS", budget)
        return budget

    def test_the_budget_of_a_run_is_five_minutes(self):
        assert _portal_base.PORTAL_WAIT_BUDGET_SECONDS == THE_WAIT_BUDGET

    def test_five_waits_of_the_longest_fit_in_the_budget_and_the_sixth_is_the_refusal(self, _no_wait):
        """The budget by its number, on the real one: five requests wait the longest wait there is, and the sixth is refused with nothing waited."""
        etl = AskingPortal()
        etl.requests = 6
        etl.extracted = [_call("new")]
        etl.session = Mock()
        etl.session.get.side_effect = [_response(429, retry_after=str(THE_LONGEST_WAIT)), _response(200)] * 6

        assert run_portal(etl) == 1

        assert etl.session.get.call_count == 11  # five requests asked twice, the sixth once
        assert _no_wait == [THE_LONGEST_WAIT] * 5

    def test_the_budget_is_counted_across_the_requests_of_one_run(self, small_budget, _no_wait):
        """What the first request waited, the second has left: its 429 names sixty seconds and forty are left, so nothing is waited and the portal is not asked again."""
        etl = AskingPortal()
        etl.requests = 2
        etl.extracted = [_call("new")]
        etl.session = Mock()
        etl.session.get.side_effect = [_response(429, retry_after="60"), _response(200), _response(429, retry_after="60"), _response(200)]

        assert run_portal(etl) == 1

        assert etl.session.get.call_count == 3
        assert _no_wait == [60]

    def test_a_wait_as_long_as_what_is_left_is_made_and_leaves_nothing(self, small_budget, _no_wait):
        """To the last second: sixty and then forty spend the hundred, and the one second the third request asks for is refused."""
        etl = AskingPortal()
        etl.requests = 3
        etl.session = Mock()
        etl.session.get.side_effect = [_response(429, retry_after="60"), _response(200), _response(429, retry_after="40"), _response(200), _response(429, retry_after="1")]

        assert run_portal(etl) == 1

        assert etl.session.get.call_count == 5
        assert _no_wait == [60, 40]

    def test_a_wait_that_does_not_fit_is_not_waited_and_raises_the_refusal(self, small_budget, caplog, _no_wait):
        """The refusal is the one of before, and one line before it says why no wait came: the status, the seconds the portal asked and the seconds left, and never the address."""
        etl = FakePortal()
        etl.session = Mock()
        ok = _response(200)
        etl.session.get.side_effect = [_response(429, retry_after="60"), ok, _response(429, retry_after="60"), _response(200)]

        with caplog.at_level(logging.WARNING, logger=etl.logger.name):
            assert etl.get(ADDRESS) is ok  # sixty of the hundred seconds waited
            with pytest.raises(PortalRefusedError) as refused:
                etl.get(ADDRESS)

        assert str(refused.value) == REFUSED
        assert etl.session.get.call_count == 3
        assert _no_wait == [60]
        assert _said_loudly(caplog) == [("WARNING", etl.logger.name, WAIT_LINE % 60), ("WARNING", etl.logger.name, NO_WAIT_LINE % (60, 40, 100))]

    def test_the_budget_is_whole_again_on_the_next_run(self, small_budget, _no_wait):
        """One budget a run: what a run waited, the next one does not owe. The same instance is run twice, as no script does (each run is a process of its own)."""
        etl = AskingPortal()
        etl.extracted = [_call("new")]
        etl.session = Mock()
        etl.session.get.side_effect = [_response(429, retry_after="60"), _response(200), _response(429, retry_after="60"), _response(200)]

        assert run_portal(etl) == 0  # a run that waited sixty of the hundred seconds
        assert run_portal(etl) == 0  # the next run waits its sixty too: the budget was whole at its start

        assert etl.session.get.call_count == 4
        assert _no_wait == [60, 60]

    def test_a_run_started_with_run_on_an_instance_that_already_waited_has_its_budget_whole(self, small_budget, _no_wait):
        """The case of T-448. The budget is made whole where the run starts, in ``on_run_start``, which ``BaseETL.run()`` calls itself: a run started
        with ``run()`` and not with ``run_portal()``, on an instance whose request outside any run already spent sixty of the hundred seconds, has the whole budget."""
        etl = AskingPortal()
        etl.extracted = [_call("new")]
        etl.session = Mock()
        etl.session.get.side_effect = [_response(429, retry_after="60"), _response(200)] * 2
        assert etl.get(ADDRESS).status_code == 200  # a request outside any run: sixty of the hundred seconds waited
        assert etl.wait_seconds_left == 40

        assert etl.run().records_loaded == 1

        assert etl.wait_seconds_left == 40  # the request of the run waited its sixty too: the budget was whole when the run started
        assert _no_wait == [60, 60]

    def test_the_budget_is_repaid_by_the_class_at_the_start_of_a_run_and_by_nothing_else(self, small_budget, monkeypatch, _no_wait):
        """Where the budget is repaid: in ``on_run_start`` of the class. ``run_portal()`` only runs: with the hook put out, a second run finds the seconds the first left."""
        etl = AskingPortal()
        etl.extracted = [_call("new")]
        etl.session = Mock()
        etl.session.get.side_effect = [_response(429, retry_after="60"), _response(200)] * 2
        monkeypatch.setattr(PortalAidETL, "on_run_start", lambda self: None, raising=False)  # the hook of the class, put out

        assert run_portal(etl) == 0  # the first run waits sixty of the hundred seconds
        assert run_portal(etl) == 1  # the second asks for sixty with forty left: the refusal

        assert _no_wait == [60]


class TestRetryAfterSeconds:
    """``Retry-After`` as a portal may write it (RFC 9110): a number of seconds, or an HTTP-date. ``retry_after_seconds`` answers how many whole seconds to wait, or None when there is no wait (T-416)."""

    NOW = datetime(2026, 12, 2, 9, 30, tzinfo=UTC)

    A_WAIT = [  # the header as a portal sends it, and the seconds to wait
        ("7", 7),
        (" 7 ", 7),
        ("120", 120),
        ("0", 0),  # a wait of none: the portal says to come back at once
        ("99999999999999999999", 99999999999999999999),  # read like any number; the maximum of the reader refuses it later
        ("Wed, 02 Dec 2026 09:30:01 GMT", 1),
        ("Wed, 02 Dec 2026 09:30:05 GMT", 5),
        ("Wed, 02 Dec 2026 10:30:05 +0100", 5),  # another zone: the same instant
        ("Wed, 02 Dec 2026 08:30:05 -0100", 5),
        ("Wed, 02 Dec 2026 09:30:05 -0000", 5),  # the zone is said to be unknown: an HTTP-date is UTC
        ("Wed, 02 Dec 2026 09:30:05", 5),  # and so is one without a zone
    ]
    NO_WAIT = [None, "", "   ", "soon", "7 minutes", "-5", "7.5", "Wed, 99 Dec 2026 09:30:05 GMT", "Sun, 06 Dec 99999 09:30:05 GMT", "Wed, 02 Dec 2026 09:30:00 GMT", "Wed, 02 Dec 2026 09:29:59 GMT"]

    @pytest.mark.parametrize(("value", "wait"), A_WAIT)
    def test_a_wait_is_read_in_both_its_forms(self, value, wait):
        assert _portal_base.retry_after_seconds(value, self.NOW) == wait

    @pytest.mark.parametrize("value", NO_WAIT)
    def test_nothing_is_read_of_a_header_that_names_no_wait(self, value):
        """A date in the past or the moment itself, a number that is not a whole one of seconds, and a text that cannot be read: no wait."""
        assert _portal_base.retry_after_seconds(value, self.NOW) is None

    def test_the_seconds_until_a_date_are_counted_up_never_down(self):
        now = self.NOW.replace(microsecond=200_000)
        assert _portal_base.retry_after_seconds("Wed, 02 Dec 2026 09:30:05 GMT", now) == 5  # four point eight: five, so that the portal is never asked before it said
        assert _portal_base.retry_after_seconds("Wed, 02 Dec 2026 09:30:00 GMT", now) is None  # the date passed while the clock moved


class TestPipeline:
    def test_transform_drops_invalid_and_duplicates_and_sorts(self):
        etl = FakePortal()
        etl.extracted = [_grant("g", "2026-11-01"), _call("c", deadline="2026-12-01"), _call("c", deadline="2026-12-01"), {"id": "broken"}, {"kind": "concesion"}]
        result = etl.transform(etl.extracted)
        assert [m.id for m in result] == ["c", "g"]

    def test_load_writes_latest_and_stamped_with_counts(self):
        etl = FakePortal()
        etl.attribution = BDNS_ATTRIBUTION
        models = etl.transform([_call("c", deadline="2026-12-01"), _grant("g", "2026-11-01")])
        etl.load(models)
        latest = etl.latest_file
        assert latest.name == "spanish_public_aid_fake_latest.json"
        assert latest.parent == Path(get_settings().project_root) / "data" / "spanish_public_aid" / "output"
        payload = json.loads(latest.read_text(encoding="utf-8"))
        assert payload["metadata"]["counts"] == {"convocatoria": 1, "concesion": 1}
        assert payload["metadata"]["territory"] == "espana"
        assert payload["metadata"]["attribution"] == BDNS_ATTRIBUTION
        assert [item["id"] for item in payload["items"]] == ["c", "g"]
        assert payload["items"][0]["deadline_date"] == "2026-12-01"
        assert payload["items"][1]["published_date"] == "2026-11-01"  # the date the freshness watcher ages
        stamped = sorted(latest.parent.glob("spanish_public_aid_fake_2*.json"))
        assert len(stamped) == 1

    def test_empty_run_keeps_the_previous_file(self):
        etl = FakePortal()
        etl.load(etl.transform([_call("c")]))
        before = etl.latest_file.read_text(encoding="utf-8")
        etl.load([])
        assert etl.latest_file.read_text(encoding="utf-8") == before

    def test_run_writes_the_latest_file(self):
        etl = FakePortal()
        etl.extracted = [_grant("g", "2026-11-01")]
        metrics = etl.run()
        assert metrics.records_loaded == 1
        assert etl.latest_file.exists()


class _Frozen(datetime):
    """A clock stopped on 2026-12-02 09:30 UTC."""

    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 2, 9, 30, tzinfo=UTC)


class TestFirstSeen:
    """A record the portal dates in no way is dated by the day the ETL first saw it (T-307)."""

    TODAY = date(2026, 12, 2)

    @pytest.fixture(autouse=True)
    def _frozen_clock(self, monkeypatch):
        monkeypatch.setattr(_portal_base, "datetime", _Frozen)

    def test_only_the_undated_records_are_stamped(self):
        undated = PortalAidModel.model_validate(_call("u"))
        known = PortalAidModel.model_validate(_call("k"))
        dated = PortalAidModel.model_validate(_call("d", deadline="2027-01-01"))
        grant = PortalAidModel.model_validate(_grant("g", "2026-11-01"))
        first_time = _portal_base.stamp_first_seen([undated, known, dated, grant], {"k": date(2026, 11, 20)}, self.TODAY)
        assert first_time == 1
        assert undated.first_seen_date == self.TODAY
        assert known.first_seen_date == date(2026, 11, 20)  # the day the previous file already had
        assert dated.first_seen_date is None and grant.first_seen_date is None

    def test_the_written_file_carries_the_day_and_the_next_run_keeps_it(self):
        etl = FakePortal()
        etl.load(etl.transform([_call("old")]))
        written = json.loads(etl.latest_file.read_text(encoding="utf-8"))["items"]
        assert [item["first_seen_date"] for item in written] == ["2026-12-02"]
        assert {m.id: m.first_seen_date for m in etl.transform([_call("old")])} == {"old": self.TODAY}

    def test_a_day_later_the_old_record_keeps_its_day_and_the_new_one_gets_today(self, monkeypatch):
        etl = FakePortal()
        etl.load(etl.transform([_call("old")]))  # with the frozen clock: first seen on 2026-12-02

        class Later(_Frozen):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 5, 9, 30, tzinfo=UTC)

        monkeypatch.setattr(_portal_base, "datetime", Later)
        by_id = {m.id: m.first_seen_date for m in etl.transform([_call("old"), _call("new")])}
        assert by_id == {"old": date(2026, 12, 2), "new": date(2026, 12, 5)}

    def test_a_previous_file_that_cannot_be_read_ends_the_run_and_writes_nothing(self, caplog):
        """The first days are nowhere else once the file is written again: a run that cannot read it ends there with ``ETLError`` and writes nothing (T-496).
        The table of ``test_unreadable_previous_file.py`` proves the reading way by way."""
        etl = FakePortal()
        etl.extracted = [_call("u")]
        held = b'{"metadata": {}, "items": [{"id": "old", "first_seen_date": "2026-11-2'  # cut where a run died while writing: not JSON
        etl.latest_file.write_bytes(held)

        with caplog.at_level(logging.WARNING, logger=etl.logger.name):
            assert run_portal(etl) == 1

        reason = f"The file of the run before could not be read whole (JSONDecodeError: {_what_the_decoder_says(held.decode('utf-8'))}): {ENDS_HERE}"
        said = [line for line in _said_loudly(caplog) if line[1] == etl.logger.name]  # the lines of the portal alone: the logger of performance says its own
        assert said == [  # the reading, then the two lines of the failure (the stage and the wrapper)
            ("ERROR", etl.logger.name, reason),
            ("ERROR", etl.logger.name, f"transform failed after 1 attempt: ETLError: {reason}"),
            ("ERROR", etl.logger.name, f"fake failed: ETLError: ETL process 'spanish_public_aid_fake' failed: ETLError: {reason}"),
        ]
        assert etl.latest_file.read_bytes() == held
        assert [path.name for path in etl.records_dir.iterdir()] == [etl.latest_file.name]  # no dated file of this run

    def test_previous_first_seen_reads_the_items_and_skips_those_without_a_day(self):
        etl = FakePortal()
        items = [{"id": "a", "first_seen_date": "2026-11-20"}, {"id": "b", "first_seen_date": None}, {"id": "c"}, {"first_seen_date": "2026-11-21"}]
        etl.latest_file.write_text(json.dumps({"metadata": {}, "items": items}), encoding="utf-8")
        assert etl._previous_first_seen() == {"a": date(2026, 11, 20)}

    def test_the_file_orders_the_undated_records_newest_seen_first(self):
        older = PortalAidModel.model_validate(_call("older"))
        newer = PortalAidModel.model_validate(_call("newer"))
        _portal_base.stamp_first_seen([older, newer], {"older": date(2026, 11, 20)}, self.TODAY)
        assert [m.id for m in sort_aids([older, newer])] == ["newer", "older"]

    def test_each_portal_has_its_own_circuit_breaker(self):
        etl = FakePortal()
        assert etl.circuit_breaker.state_file == Path(get_settings().project_root) / "data" / "spanish_public_aid" / "circuit_breakers" / "fake" / "circuit_breaker.json"

    def test_run_portal_exit_codes(self):
        failing = Mock()
        failing.run.side_effect = PortalRefusedError("HTTP 403")
        failing.logger.error = Mock()
        assert run_portal(failing) == 1
        assert run_portal(Mock()) == 0


class OtherPortal(FakePortal):
    """A second portal, to run next to the first."""

    portal = "other"
    file_stem = "spanish_public_aid_other"


class TestOneNamePerPortal:
    """T-242: the seven portal ETLs shared the name "spanish_public_aid", so each run overwrote the summary of the six others and the
    metrics counted them as one ETL. Each has its own name now; the records stay in the shared folder every reader opens, and the
    circuit breakers keep their key and their state file."""

    def test_the_name_is_the_aid_name_and_the_portal(self):
        etl = FakePortal()
        root = Path(get_settings().project_root)
        assert etl.name == "spanish_public_aid_fake"
        assert etl.output_dir == root / "data" / "spanish_public_aid_fake" / "output"  # its own run summaries
        assert etl.records_dir == root / "data" / "spanish_public_aid" / "output"  # the records, where every reader opens them
        assert etl.latest_file == etl.records_dir / "spanish_public_aid_fake_latest.json"
        assert (etl.circuit_breaker.etl_name, etl.circuit_breaker.state_file) == ("spanish_public_aid:fake", root / "data" / "spanish_public_aid" / "circuit_breakers" / "fake" / "circuit_breaker.json")

    def test_the_eight_portals_have_eight_distinct_names(self):
        names = {name: getattr(spanish_public_aid, name)().name for name in spanish_public_aid.__all__}
        assert sorted(names.values()) == [
            "spanish_public_aid_burjassot",
            "spanish_public_aid_espana_concesiones",
            "spanish_public_aid_espana_convocatorias",
            "spanish_public_aid_godella",
            "spanish_public_aid_gva_convocatorias",
            "spanish_public_aid_gva_oberta",
            "spanish_public_aid_labora",
            "spanish_public_aid_valencia",
        ]

    def test_each_run_writes_its_own_summary_and_its_own_key_in_the_metrics(self):
        quiet, busy = FakePortal(), OtherPortal()
        quiet.extracted, busy.extracted = [], [_call("c")]
        quiet.run()
        busy.run()

        def summary(etl: PortalAidETL) -> dict:
            return json.loads((etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))

        assert (summary(quiet)["etl_name"], summary(quiet)["status"]) == ("spanish_public_aid_fake", "empty")
        assert (summary(busy)["etl_name"], summary(busy)["status"]) == ("spanish_public_aid_other", "ok")
        aggregate = json.loads((Path(get_settings().project_root) / "data" / "metrics" / "etl_runs_latest.json").read_text(encoding="utf-8"))
        assert {"spanish_public_aid_fake", "spanish_public_aid_other"} <= set(aggregate["runs"])
        assert "spanish_public_aid" not in aggregate["runs"]
        assert [path.name for path in busy.records_dir.glob("*_latest.json")] == ["spanish_public_aid_other_latest.json"]  # the busy one wrote where every reader looks; the quiet one wrote nothing

    def test_a_run_writes_every_line_under_the_name_the_base_gave(self, caplog):
        """T-447 (4). The constructor of the portal replaced the logger the base had built for the instance and its timer, ``ETL.spanish_public_aid_fake``, by
        a child of the aid name, ``ETL.spanish_public_aid.fake``: the lines of the timer of a run and those of the portal went under two names. A run writes
        under one, as every ETL does; the lines that name the portal keep naming it in their text, and the logger's name holds it too."""
        etl = AskingPortal()
        etl.extracted = [_call("new")]
        etl.session = Mock()
        etl.session.get.side_effect = [_response(429, retry_after="7"), _response(200)]

        with caplog.at_level(logging.DEBUG):  # every line of the run, at every level
            assert run_portal(etl) == 0

        said = [(record.levelname, record.name, record.getMessage()) for record in caplog.records]
        assert {name for _, name, _ in said if name.startswith("ETL.")} == {etl.logger.name}
        timer = [(level, name) for level, name, message in said if message.startswith(("Starting operation: ", "Operation "))]
        assert [level for level, _ in timer] == ["INFO", "INFO"] and {name for _, name in timer} == {etl.logger.name}  # the timer of the run too
        assert [(level, name, message) for level, name, message in said if " fake" in message] == [
            ("INFO", etl.logger.name, "1 fake records seen for the first time"),
            ("INFO", etl.logger.name, f"Saved 1 fake records to {etl.latest_file}"),
        ]

    def test_a_failed_run_writes_its_lines_under_the_name_the_base_gave(self, caplog):
        """The two ERROR lines of a run that fails (T-423: the stage's and the wrapper's), the timer's line of the end, and every other: under one name."""
        etl = AskingPortal()
        etl.session = Mock()
        etl.session.get.return_value = _response(403)

        with caplog.at_level(logging.DEBUG):  # the timer says the end of a failed run at DEBUG (T-423)
            assert run_portal(etl) == 1

        assert {record.name for record in caplog.records if record.name.startswith("ETL.")} == {etl.logger.name}
        said = "PortalRefusedError: HTTP 403, the site refuses automated reads"
        assert [(record.levelname, record.getMessage()) for record in caplog.records if record.levelname == "ERROR"] == [
            ("ERROR", f"extract failed after 1 attempt: {said}"),
            ("ERROR", f"fake failed: ETLError: ETL process '{etl.name}' failed: {said}"),
        ]

    def test_the_breaker_of_the_portal_writes_under_the_name_the_base_gave(self, caplog):
        """T-456. The portal builds its own breaker, and the breaker wrote under ``src.etl.circuit_breaker``: whoever read the log of a
        portal did not see that its breaker had opened. It is built with the logger of the instance: the line of the trip, and the
        WARNING that says the breaker is open when the next run is skipped, come under the name of the portal."""
        etl = AskingPortal()
        etl.circuit_breaker.failure_threshold = 1  # one failure opens it
        etl.session = Mock()
        etl.session.get.return_value = _response(403)
        assert etl.circuit_breaker.logger is etl.logger

        with caplog.at_level(logging.DEBUG):
            assert run_portal(etl) == 1
            assert run_portal(etl) == 0  # the breaker is open: the run is skipped, exit 0

        of_the_breaker = [(record.levelname, record.name, record.getMessage()) for record in caplog.records if record.getMessage().startswith("Circuit breaker for")]
        assert of_the_breaker[0] == ("ERROR", etl.logger.name, "Circuit breaker for spanish_public_aid:fake TRIPPED after 1 failures.")
        assert of_the_breaker[1][:2] == ("WARNING", etl.logger.name) and of_the_breaker[1][2].startswith("Circuit breaker for spanish_public_aid:fake is OPEN")
        assert not [record for record in caplog.records if record.name == breaker_module.logger.name]  # read off the module (T-491): never typed

    def test_the_empty_run_trail_of_the_cycle_sees_each_portal_apart(self, tmp_path, monkeypatch):
        """The orchestrator names the runs of a cycle that ended without records (T-214) from data/<name>/output/run_summary_latest.json:
        with one summary per portal, a quiet portal is named next to a busy one instead of being overwritten by it."""
        import run_all_etl_orchestrator as orch

        monkeypatch.chdir(tmp_path)  # the summaries are read under data/ of the working directory, which is the project root here
        quiet, busy = FakePortal(), OtherPortal()
        quiet.extracted, busy.extracted = [], [_call("c")]
        quiet.run()
        busy.run()
        assert orch.report_empty_runs(datetime.utcnow() - timedelta(hours=1)) == [("spanish_public_aid_fake", 1)]

    def test_the_purge_reaches_the_summaries_and_the_shared_records(self):
        """BaseETL purges its own folder after a run that loaded records; the timestamped records of this portal sit in the shared
        folder, so the purge runs there too, on the same rule: older than the retention, never a *_latest*."""
        etl = FakePortal()
        old = time.time() - 100 * 86400
        stale_record = etl.records_dir / "spanish_public_aid_fake_20260101_000000.json"
        stale_summary = etl.output_dir / "run_summary_20260101_000000.json"
        kept_record = etl.records_dir / "spanish_public_aid_fake_latest.json"
        for path in (stale_record, stale_summary):
            path.write_text("{}", encoding="utf-8")
            os.utime(path, (old, old))
        # The latest file as the ETL writes it: the run reads it back for the first-seen dates before anything is written (T-496)
        kept_record.write_text(json.dumps({"metadata": {}, "items": [{"id": "kept", "first_seen_date": "2026-01-01"}]}), encoding="utf-8")
        os.utime(kept_record, (old, old))
        etl.extracted = [_call("c")]
        etl.run()
        assert not stale_record.exists() and not stale_summary.exists()
        assert kept_record.exists() and json.loads(kept_record.read_text(encoding="utf-8"))["items"]  # rewritten by the run, never purged
        assert etl.output_dir == Path(get_settings().project_root) / "data" / "spanish_public_aid_fake" / "output"  # the purge left it where it was


class TestBdnsRecords:
    def test_call_record_from_list_item_only(self):
        record = bdns_call_record(
            {"numeroConvocatoria": "933172", "descripcion": "Décima convocatoria PEISS 2026", "fechaRecepcion": "2026-10-02", "nivel2": "BURJASSOT", "nivel3": "AYUNTAMIENTO DE BURJASSOT"},
            territory=AidTerritory.BURJASSOT,
            source_name="BDNS · Burjassot",
        )
        assert record["kind"] == AidKind.CALL.value
        assert record["territory"] == "burjassot"
        assert record["bdns_id"] == "933172"
        assert record["registered_date"] == date(2026, 10, 2)
        assert record["organizing_body"] == "AYUNTAMIENTO DE BURJASSOT"
        assert record["region"] == "BURJASSOT"
        assert record["url"].endswith("/convocatorias/933172")
        assert record["deadline_date"] is None
        assert record["open_for_applications"] is None
        assert record["status"] is None

    def test_call_record_with_detail(self):
        with open(FIXTURES_DIR / "bdns_convocatoria_detail.json", encoding="utf-8") as handle:
            detail = json.load(handle)
        record = bdns_call_record({"numeroConvocatoria": "926783"}, territory=AidTerritory.ESPANA, source_name="BDNS", detail=detail, today=date(2026, 12, 1))
        assert record["bdns_id"] == "926783"
        assert record["deadline_date"] == date(2026, 12, 31)
        assert record["amount"] == 2400.76
        assert record["open_ended"] is False  # BDNS abierto: has a closing date
        assert record["open_for_applications"] is True
        assert record["status"] == "Abierta"
        assert record["region"].startswith("ES513")

    def test_call_status_reads_the_dates_not_the_abierto_flag(self):
        today = date(2026, 12, 1)
        assert bdns_call_status(date(2026, 12, 18), None, False, today) == ("Abierta", True)  # Burjassot's ordinary calls
        assert bdns_call_status(date(2026, 11, 30), None, False, today) == ("Cerrada", False)
        assert bdns_call_status(None, None, True, today) == ("Abierta sin plazo", True)  # convenios, nominative subsidies
        assert bdns_call_status(None, None, False, today) == (None, None)  # BDNS publishes nothing usable
        assert bdns_call_status(None, None, None, today) == (None, None)

    def test_a_call_whose_period_has_not_started_is_upcoming_not_closed(self):
        """«Próxima», and not open for applications: GVA's 2027-01-19 → 2027-02-09 call read before its period (T-305)."""
        today = date(2026, 12, 1)
        assert bdns_call_status(date(2027, 2, 9), date(2027, 1, 19), False, today) == ("Próxima", False)
        assert bdns_call_status(date(2027, 2, 9), date(2027, 1, 19), False, date(2027, 1, 19)) == ("Abierta", True)  # the first day of the period
        assert bdns_call_status(date(2026, 11, 30), date(2026, 7, 13), False, today) == ("Cerrada", False)  # a deadline that passed is closed, whatever the opening
        assert bdns_call_status(date(2027, 2, 9), None, False, today) == ("Abierta", True)  # no opening published: the deadline alone decides, as before

    def test_call_record_without_title_is_dropped(self):
        assert bdns_call_record({"numeroConvocatoria": "1"}, territory=AidTerritory.ESPANA, source_name="BDNS") is None

    def test_grant_record(self):
        item = {
            "codConcesion": "SB158009674",
            "fechaConcesion": "2026-10-19",
            "beneficiario": "B98707979 GRUPO A RIURE S.L.U",
            "instrumento": "SUBVENCIÓN y ENTREGA DINERARIA SIN CONTRAPRESTACIÓN ",
            "importe": 623.54,
            "numeroConvocatoria": "904647",
            "convocatoria": "AYUDAS SOCIALES 2026",
            "nivel2": "BURJASSOT",
            "nivel3": "AYUNTAMIENTO DE BURJASSOT",
        }
        record = bdns_grant_record(item, territory=AidTerritory.BURJASSOT, source_name="BDNS · Burjassot")
        assert record["kind"] == AidKind.GRANT.value
        assert record["concession_date"] == date(2026, 10, 19)
        assert record["amount"] == 623.54
        assert record["beneficiary"] == "GRUPO A RIURE S.L.U"
        assert record["beneficiary_id"] == "B98707979"
        assert record["bdns_id"] == "904647"
        assert record["title"] == "AYUDAS SOCIALES 2026"
        assert record["status"] == "Subvención y entrega dineraria sin contraprestación"
        assert record["id"] == bdns_grant_record(item, territory=AidTerritory.BURJASSOT, source_name="other")["id"]

    def test_grant_record_without_beneficiary_is_dropped(self):
        assert bdns_grant_record({"importe": 1.0}, territory=AidTerritory.ESPANA, source_name="BDNS") is None

    def test_organ_ids(self):
        etl = FakePortal()
        with open(FIXTURES_DIR / "bdns_organos_codigo_L01460787.json", encoding="utf-8") as handle:
            payload = json.load(handle)
        with patch.object(etl, "get_json", return_value=payload) as get_json:
            assert bdns_organ_ids(etl, "L01460787") == ("L", [2308])
        assert get_json.call_args.kwargs["params"] == {"codigo": "L01460787"}

    def test_organ_ids_unknown_code_is_unavailable(self):
        etl = FakePortal()
        with patch.object(etl, "get_json", return_value={"tipoAdmon": "L", "ids": []}), pytest.raises(PortalUnavailableError):
            bdns_organ_ids(etl, "L00000000")

    def test_pages_read_content_only(self):
        etl = FakePortal()
        with patch.object(etl, "get_json", return_value={"content": [{"id": 1}, "junk"], "totalElements": 2}) as get_json:
            assert bdns_concessions_page(etl, vpd="L462508") == [{"id": 1}]
        assert get_json.call_args.kwargs["params"]["order"] == "fechaConcesion"

    def test_enrich_calls_fills_only_the_newest_undated_calls(self):
        etl = FakePortal()
        detail = {
            "codigoBDNS": "1",
            "descripcion": "Call 1 (detail)",
            "abierto": False,
            "fechaFinSolicitud": "2026-12-31",
            "presupuestoTotal": 1000,
            "organo": {"nivel3": "ORG"},
            "regiones": [{"descripcion": "ES530 - Valencia"}],
        }
        asked: list[str] = []

        def fake_detail(_etl, num_conv):
            asked.append(num_conv)
            return dict(detail, codigoBDNS=num_conv) if num_conv == "a" else {}

        records = [_call("a", registered="2026-11-01"), _call("b", registered="2026-10-01"), _call("c", registered="2026-09-01"), _call("d", deadline="2026-12-15", registered="2026-08-01")]
        for record in records:
            record["bdns_id"] = record["id"]
        with patch.object(_portal_base, "bdns_call_detail", side_effect=fake_detail):
            result = bdns_enrich_calls(etl, records, max_details=2, source_name="Fake portal", today=date(2026, 12, 1))  # the fixture's call is open on that day, whatever today is (T-320)
        assert asked == ["a", "b"]
        assert result[0]["title"] == "Call 1 (detail)"
        assert result[0]["deadline_date"] == date(2026, 12, 31)
        assert result[0]["amount"] == 1000
        assert result[0]["open_for_applications"] is True
        assert result[0]["status"] == "Abierta"  # deadline ahead
        assert result[0]["open_ended"] is False
        assert result[0]["organizing_body"] == "ORG"
        assert result[0]["region"] == "ES530 - Valencia"
        assert result[1]["deadline_date"] is None  # BDNS had no detail: left as it was
        assert result[2]["bdns_id"] == "c" and result[2]["deadline_date"] is None
        assert result[3]["deadline_date"] == "2026-12-15"  # already dated: never asked


class TestPortalAidModel:
    """The two dates every record offers: the one the tab shows and the one the freshness watcher ages."""

    @staticmethod
    def _model(**fields) -> PortalAidModel:
        return PortalAidModel.model_validate(_portal_base.new_record(**fields))

    def test_published_date_is_the_concession_or_the_registration(self):
        grant = self._model(id="g", kind="convocatoria", territory="espana", title="t", source_name="s", concession_date="2026-11-01", registered_date="2026-10-01")
        assert grant.published_date == date(2026, 11, 1)
        call = self._model(id="c", kind="convocatoria", territory="espana", title="t", source_name="s", registered_date="2026-10-01", deadline_date="2027-01-01")
        assert call.published_date == date(2026, 10, 1)  # never the deadline: it lies ahead and cannot age
        assert self._model(id="u", kind="convocatoria", territory="espana", title="t", source_name="s").published_date is None

    def test_reference_date_is_what_the_tab_shows(self):
        grant = self._model(id="g", kind="concesion", territory="espana", title="t", source_name="s", concession_date="2026-11-01", registered_date="2026-10-01")
        assert grant.reference_date == date(2026, 11, 1)
        call = self._model(id="c", kind="convocatoria", territory="espana", title="t", source_name="s", registered_date="2026-10-01", deadline_date="2027-01-01")
        assert call.reference_date == date(2027, 1, 1)
        call.deadline_date = None
        assert call.reference_date == date(2026, 10, 1)

    def test_reference_date_falls_back_to_the_day_first_seen(self):
        call = self._model(id="c", kind="convocatoria", territory="espana", title="t", source_name="s", first_seen_date="2026-11-20")
        assert call.reference_date == date(2026, 11, 20)
        call.registered_date = date(2026, 11, 25)
        assert call.reference_date == date(2026, 11, 25)
        call.registered_date = None
        assert call.published_date is None  # the day it was first seen never ages a record for the watcher

    def test_published_date_is_serialized_with_the_record(self):
        model = self._model(id="g", kind="concesion", territory="valencia", title="t", source_name="s", concession_date="2026-11-01")
        assert model.model_dump(mode="json")["published_date"] == "2026-11-01"

    def test_territory_labels_are_spanish(self):
        assert [territory.label for territory in AidTerritory] == ["Burjassot", "València", "Godella", "Comunitat Valenciana", "España"]


class TestWiring:
    """An ETL nobody runs, or whose file nothing reads, is an invisible source: the registries (orchestrator, loader, watcher, tab, API) must agree."""

    REPO_ROOT = Path(__file__).resolve().parents[2]

    def test_every_portal_etl_is_run_and_its_file_is_read_and_watched(self):
        from src.services.data_loader import SPANISH_AID_SOURCES_CONFIG
        from src.watchers.data_freshness_watcher import SOURCE_FILES

        orchestrator = (self.REPO_ROOT / "run_all_etl_orchestrator.py").read_text(encoding="utf-8")
        assert len(spanish_public_aid.__all__) == 8  # España calls and grants, GVA grants and calls, LABORA, València, Godella, Burjassot
        for name in spanish_public_aid.__all__:
            etl_class = getattr(spanish_public_aid, name)
            script = Path(inspect.getfile(etl_class)).relative_to(self.REPO_ROOT).as_posix()
            assert f'"{script}"' in orchestrator, f"{script} is not in ETL_SCRIPTS"

            file_name = f"{etl_class.file_stem}_latest.json"
            sources = [key for key, config in SPANISH_AID_SOURCES_CONFIG.items() if Path(config["path"]).name == file_name]
            assert sources == [etl_class.portal.replace("-", "_")], f"{file_name} in SPANISH_AID_SOURCES_CONFIG: {sources}"
            assert SPANISH_AID_SOURCES_CONFIG[sources[0]]["territory"] == etl_class.territory.value

            watched = [entry for entry in SOURCE_FILES if Path(entry["path"]).name == file_name]
            assert len(watched) == 1, f"{file_name} in SOURCE_FILES: {watched}"
            assert watched[0]["path"] == Path(SPANISH_AID_SOURCES_CONFIG[sources[0]]["path"]).as_posix().split("/data/")[-1]
            assert watched[0]["warn_hours"] == 26 and watched[0]["critical_hours"] == 168  # every cycle, like the other ETLs

    def test_the_files_the_dashboard_reads_are_the_registered_ones(self):
        from src.services.data_loader import SPANISH_AID_SOURCES_CONFIG
        from src.web.dashboard.components import spanish_public_aid_tab as tab

        assert set(tab.AID_FILES) == set(SPANISH_AID_SOURCES_CONFIG)
        assert {key: Path(entry["path"]).name for key, entry in tab.AID_FILES.items()} == {key: Path(config["path"]).name for key, config in SPANISH_AID_SOURCES_CONFIG.items()}
        assert all(entry["territory"] == SPANISH_AID_SOURCES_CONFIG[key]["territory"] for key, entry in tab.AID_FILES.items())

    def test_the_api_lists_the_same_files(self):
        from src.api import public as public_api
        from src.services.data_loader import SPANISH_AID_SOURCES_CONFIG

        listed = [(source["key"], source["file"], source["territory"]) for source in public_api.AID_SOURCES]
        assert listed == [(key, Path(config["path"]).name, config["territory"]) for key, config in SPANISH_AID_SOURCES_CONFIG.items()]
