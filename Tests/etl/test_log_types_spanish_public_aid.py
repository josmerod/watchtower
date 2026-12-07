"""What the modules of ``src/etl/spanish_public_aid`` say of a failed request (T-410): the type of the error with its status, never its message nor an address.

The message of a failed request repeats the whole address that was asked for, with its query string, and an address can
carry a credential. A line that quoted the exception printed all of it. The errors of the portals were built with the
address too: a line that said of them what ``error_text`` says could name their class alone, and the status went with
the address. They say the status, or the class of the error of the request, and nothing else now.

The session of the portal is doubled: ``get`` raises an error whose message holds a made-up address with a made-up key,
or answers with a status. The wait a 429 asks for goes through a name of the module, doubled too (T-416): no test waits.
A 429 that asks for longer than this reader ever waits is the refusal it was, and one line says both seconds (T-447).
A portal is run as the orchestrator runs it, and three things are read: the log (no line at
WARNING or above, nor anything captured, holds the address or the key; each line names the class and the status), the
record of the run (its summary and its metrics, which the Metrics tab reads, say the class and the status), and the exit
code, which is the one before.

Every address is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``). No request leaves
this file, and every file a run writes goes to the temporary project root of its test.
"""

import json
import logging
from pathlib import Path
from typing import TypeVar
from urllib.parse import urlsplit

import pytest
import requests

from Tests.etl import etl_log_types_support as s
from src.config.settings import get_settings
from src.etl.spanish_public_aid import _portal_base as portal
from src.etl.spanish_public_aid import gva_subvenciones_etl as gva
from src.exceptions.base import error_frames, error_text
from src.models.spanish_public_aid import AidTerritory
from src.utils.logging import StructuredFormatter

HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"  # made up, as the address is
ADDRESS = f"https://{HOST}/list?key={KEY}"  # an address that carries the key in its query string

PORTAL = "toy"
NAME = f"{portal.AID_ETL_NAME}_{PORTAL}"  # the name of the ETL, as the base class builds it from the portal
LOGGER = f"ETL.{NAME}"  # the name the base class gives the logger of a portal, and to its timer: a run writes under this one name (T-447)
ATTEMPTS = portal.PORTAL_ATTEMPTS  # a network failure or a 5xx gets one attempt more
GVA_PORTAL = "gva-oberta"
GVA_LOGGER = f"ETL.{portal.portal_etl_name(GVA_PORTAL)}"  # the portal has a hyphen, and the name of an ETL spells it with an underscore
THE_WAIT = f"Attempt 1/{ATTEMPTS} got HTTP 429: waiting 60 s as the portal asks, then asking once more"  # the one line of the wait a 429 asks for (T-416): the status and the seconds
THE_WAIT_NOT_MADE = f"Attempt 1/{ATTEMPTS} got HTTP 429: not waiting the 60 s the portal asks, 0 s left of the 60 s of waits a run makes"  # the one line of a wait the budget of the run cannot pay (T-416): the status and the seconds
THE_WAIT_TOO_LONG = f"Attempt 1/{ATTEMPTS} got HTTP 429: not waiting the 120 s the portal asks, longer than the 60 s this reader waits at most"  # the one line of a wait past the longest this reader makes (T-447): the status and both seconds

_Mistake = TypeVar("_Mistake", bound=BaseException)
_Answer = BaseException | requests.Response


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The wait a 429 asks for goes through ``_sleep``, a name of the module looked up when the call is made (T-416): doubled here, so that no test waits. The list holds what each wait asked for, in seconds."""
    slept: list[int] = []
    monkeypatch.setattr(portal, "_sleep", slept.append)
    return slept


def raised(error: _Mistake) -> _Mistake:
    """``error``, raised here and caught at once: it carries a frame, as the error of a request does when it reaches a handler."""
    with pytest.raises(type(error)) as caught:
        raise error
    return caught.value


def no_answer() -> requests.exceptions.ConnectionError:
    """The error of a request nobody answered, as ``requests`` writes it: its message names the path that was asked for, the key included."""
    text = f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: {urlsplit(ADDRESS).path}?key={KEY} (Caused by NameResolutionError('<urllib3.connection.HTTPSConnection object>: Failed to resolve '{HOST}' ([Errno 11001] getaddrinfo failed)'))"
    return raised(requests.exceptions.ConnectionError(text))


def answer(status: int, body: bytes = b"", headers: dict[str, str] | None = None) -> requests.Response:
    """An answer of the portal, as ``requests`` holds it: the address that was asked for, the status, the headers and the body."""
    response = requests.Response()
    response.url = ADDRESS
    response.status_code = status
    response._content = body
    response.headers.update(headers or {})
    return response


def a_challenge() -> requests.Response:
    """A 403 as a layer that stops automated reads gives it: a challenge page, named by its header."""
    return answer(403, b"<html><head><title>Just a moment...</title></head><body></body></html>", {"Server": "cloudflare", "Cf-Mitigated": "challenge", "Content-Type": "text/html"})


def a_rate_limit() -> requests.Response:
    """A 429 with the delay the site asks for: sixty seconds, the longest this reader waits (T-416)."""
    return answer(429, headers={"Retry-After": "60"})


def a_rate_limit_without_a_delay() -> requests.Response:
    """A 429 that says in no way when to come back."""
    return answer(429)


def a_rate_limit_asking_more_than_this_reader_waits() -> requests.Response:
    """A 429 asking to wait longer than this reader ever waits: a refusal at once (T-416), said with its seconds (T-447)."""
    return answer(429, headers={"Retry-After": "120"})


def a_gone_page() -> requests.Response:
    """A 404: the page is not there any more."""
    return answer(404)


def a_server_error() -> requests.Response:
    """A 503: the portal is down for a moment."""
    return answer(503, b"<html><head><title>Service Unavailable</title></head></html>")


def says_nothing_of_it(*texts: str) -> None:
    """``texts`` hold neither the address, nor its host, nor the key."""
    for text in texts:
        assert HOST not in text and KEY not in text and "example" not in text, text


def functions_in(frames: str) -> list[str]:
    """The function of each frame of ``frames``, the most recent call first."""
    return [line.rstrip().rsplit(" ", 1)[-1] for line in frames.splitlines() if line.startswith('  File "')]


def as_logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every record captured, as the rotating file of the project writes it."""
    return [StructuredFormatter().format(record) for record in caplog.records]


class _Session:
    """The session of a portal: each GET raises the next error it was given, or answers with the next response; the last one repeats."""

    def __init__(self, *answers: _Answer) -> None:
        self.answers = list(answers)
        self.asked: list[str] = []

    def get(self, url: str, **options: object) -> requests.Response:
        self.asked.append(url)
        found = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(found, BaseException):
            raise found
        return found


class _ToyPortal(portal.PortalAidETL):
    """The smallest portal, built as the eight portals are, so that its run writes what a run writes; what it answers is set by each test."""

    portal = PORTAL
    file_stem = NAME
    territory = AidTerritory.ESPANA
    source_name = "Toy portal"

    def __init__(self, *answers: _Answer) -> None:
        super().__init__()
        self.request_delay_seconds = 0  # no second is waited between two attempts
        self.session = _Session(*answers)  # the portal is asked nowhere: every GET is answered here

    def extract(self) -> list[dict[str, object]]:
        self.get(ADDRESS)
        return []


class _PagingToyPortal(_ToyPortal):
    """The toy portal asking twice, as the portals that page do."""

    def extract(self) -> list[dict[str, object]]:
        self.get(ADDRESS)
        self.get(ADDRESS)
        return []


# --- One polite GET: what the error it raises says ---#


def test_an_attempt_that_cannot_connect_is_logged_by_its_number_and_the_type_of_the_error(caplog: pytest.LogCaptureFixture) -> None:
    """The line of an attempt that failed named the address that was asked for, the key included, and quoted the error of the request. The error
    the attempts leave was built with the address and quoted that error again. One attempt more, then the run fails, as before."""
    etl = _ToyPortal(no_answer())

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        with pytest.raises(portal.PortalUnavailableError) as failed:
            etl.get(ADDRESS)

    assert str(failed.value) == f"unreachable after {ATTEMPTS} attempts: ConnectionError"  # the class of the error of the request, never its message
    assert len(etl.session.asked) == ATTEMPTS  # a network failure gets one attempt more, as before
    assert [line.message for line in s.loud(caplog, LOGGER)] == [f"Attempt {attempt}/{ATTEMPTS} failed: ConnectionError" for attempt in (1, 2)]
    says_nothing_of_it(str(failed.value), caplog.text, *as_logged(caplog))


def test_an_attempt_that_got_a_server_error_is_logged_by_its_number_and_its_status(caplog: pytest.LogCaptureFixture) -> None:
    """The line of an attempt that got a 5xx named the address that was asked for, and so did the error the attempts leave. Its status stays;
    one attempt more, then the run fails, as before."""
    etl = _ToyPortal(a_server_error())

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        with pytest.raises(portal.PortalUnavailableError) as failed:
            etl.get(ADDRESS)

    assert str(failed.value) == f"unreachable after {ATTEMPTS} attempts: HTTP 503"
    assert len(etl.session.asked) == ATTEMPTS
    assert [line.message for line in s.loud(caplog, LOGGER)] == [f"Attempt {attempt}/{ATTEMPTS} got HTTP 503" for attempt in (1, 2)]
    says_nothing_of_it(str(failed.value), caplog.text, *as_logged(caplog))


@pytest.mark.parametrize(
    ("refusal", "said", "asked", "waited", "lines"),
    [
        (a_challenge, "HTTP 403, the site refuses automated reads", 1, [], []),
        (a_rate_limit_without_a_delay, "HTTP 429, the site refuses automated reads", 1, [], []),
        (a_rate_limit, "HTTP 429, the site refuses automated reads", 2, [60], [THE_WAIT]),
        (a_rate_limit_asking_more_than_this_reader_waits, "HTTP 429, the site refuses automated reads", 1, [], [THE_WAIT_TOO_LONG]),
        (a_gone_page, "HTTP 404", 1, [], []),
    ],
    ids=["403-by-challenge", "429-without-a-delay", "429", "429-with-a-longer-delay", "404"],
)
def test_a_refusal_raises_an_error_that_says_its_status_and_never_the_address(refusal, said: str, asked: int, waited: list[int], lines: list[str], _no_wait: list[int], caplog: pytest.LogCaptureFixture) -> None:
    """A refusal is never asked again, as before, with the one exception of T-416: a 429 whose ``Retry-After`` names a wait gets that wait and one request more,
    and a second 429 is the refusal. The error it raised was built with the address that was refused, so its status could not be said without the address:
    what error_text keeps is the status. The line of the wait says the status and the seconds, and so does the one of a wait past the longest this reader
    makes (T-447), which says both seconds."""
    etl = _ToyPortal(refusal())

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        with pytest.raises(portal.PortalRefusedError) as failed:
            etl.get(ADDRESS)

    assert str(failed.value) == said
    assert error_text(failed.value) == f"PortalRefusedError: {said}"
    assert len(etl.session.asked) == asked
    assert _no_wait == waited
    assert s.loud(caplog, LOGGER) == [s.Said("WARNING", line, False) for line in lines]  # a refusal is said once, by the run; a wait once, by its line; a wait this reader never makes, once, with its seconds
    says_nothing_of_it(str(failed.value), caplog.text, *as_logged(caplog))


def test_an_answer_that_is_not_json_raises_an_error_without_the_request_error_beneath_it(caplog: pytest.LogCaptureFixture) -> None:
    """The page answered, and what it showed was not JSON. The error was built with the address and raised over the error of the JSON reader,
    which is one of ``requests``: over one, an error gives its class alone to error_text."""
    etl = _ToyPortal(answer(200, b"<html>a page, and not JSON</html>"))

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        with pytest.raises(portal.PortalUnavailableError) as failed:
            etl.get_json(ADDRESS)

    assert str(failed.value) == "did not return JSON"
    assert failed.value.__cause__ is None and failed.value.__suppress_context__  # raised from None: the reader's error stays under no line nor frame
    assert error_text(failed.value) == "PortalUnavailableError: did not return JSON"
    assert "JSONDecodeError" not in error_frames(failed.value)
    says_nothing_of_it(str(failed.value), caplog.text, *as_logged(caplog))


# --- The end of a run: its line, its record and its exit code ---#

RUNS = [  # what the portal answers, the lines of the attempts before it, what the run says of the error, how many times the portal is asked
    pytest.param(a_challenge, [], "PortalRefusedError: HTTP 403, the site refuses automated reads", 1, id="403-by-challenge"),
    pytest.param(a_rate_limit_without_a_delay, [], "PortalRefusedError: HTTP 429, the site refuses automated reads", 1, id="429-without-a-delay"),
    pytest.param(a_rate_limit, [THE_WAIT], "PortalRefusedError: HTTP 429, the site refuses automated reads", 2, id="429"),
    pytest.param(a_rate_limit_asking_more_than_this_reader_waits, [THE_WAIT_TOO_LONG], "PortalRefusedError: HTTP 429, the site refuses automated reads", 1, id="429-with-a-longer-delay"),
    pytest.param(a_gone_page, [], "PortalRefusedError: HTTP 404", 1, id="404"),
    pytest.param(a_server_error, [f"Attempt {attempt}/{ATTEMPTS} got HTTP 503" for attempt in (1, ATTEMPTS)], f"PortalUnavailableError: unreachable after {ATTEMPTS} attempts: HTTP 503", ATTEMPTS, id="5xx"),
    pytest.param(no_answer, [f"Attempt {attempt}/{ATTEMPTS} failed: ConnectionError" for attempt in (1, ATTEMPTS)], f"PortalUnavailableError: unreachable after {ATTEMPTS} attempts: ConnectionError", ATTEMPTS, id="no-answer"),
]


@pytest.mark.parametrize(("answers", "attempts", "said", "asked"), RUNS)
def test_a_run_the_portal_fails_says_in_its_line_and_its_record_the_class_and_the_status(answers, attempts: list[str], said: str, asked: int, caplog: pytest.LogCaptureFixture) -> None:
    """The portal is run as the orchestrator runs it. Its last line, and the record the Metrics tab reads, said the class of the error alone:
    the errors were built with the address, and the status went with it. The run exits 1, as before."""
    etl = _ToyPortal(answers())

    with caplog.at_level(logging.DEBUG, logger=LOGGER):  # DEBUG too: the line of the base class goes out there since T-423
        assert portal.run_portal(etl) == 1

    assert len(etl.session.asked) == asked  # a refusal is never asked again, after the one wait a 429 that names one gets (T-416); a 5xx or a network failure gets one attempt more, as before
    assert s.loud(caplog, LOGGER) == [s.Said("WARNING", line, False) for line in attempts] + [  # the stage and the wrapper: two lines, one thing said
        s.Said("ERROR", f"extract failed after 1 attempt: {said}", False),
        s.Said("ERROR", f"{PORTAL} failed: ETLError: ETL process '{NAME}' failed: {said}", False),
    ]
    # The base class said the failure once, where the stage failed (T-423): its line of ``handle_exception`` goes out at DEBUG
    assert [(record.levelname, record.getMessage()) for record in caplog.records if record.getMessage().startswith("Exception occurred")] == [("DEBUG", f"Exception occurred in {NAME}: {said}")]

    summary = json.loads((etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert (summary["etl_name"], summary["status"], summary["success"], summary["error_count"]) == (NAME, "failed", False, 1)
    detail, *others = summary["errors_detail"]
    assert not others
    kind = said.partition(":")[0]
    assert (detail["message"], detail["type"]) == (said, kind)  # the record names the class and says the status
    assert detail["stack_trace"].endswith(f"{portal.__name__}.{kind}: {said}\n")  # the frames stay, without one message
    assert functions_in(detail["stack_trace"])[-2:] == ["extract", "get"]

    root = Path(get_settings().project_root)
    written = {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8", errors="replace") for path in sorted(root.rglob("*")) if path.is_file()}
    # The record of the run is in three files: the summary, the metrics of the ETL and the aggregate of the runs
    assert {f"data/{NAME}/output/run_summary_latest.json", f"data/metrics/{NAME}/latest_metrics.json", "data/metrics/etl_runs_latest.json"} <= set(written)
    assert json.loads(written[f"data/metrics/{NAME}/latest_metrics.json"])["errors_detail"] == summary["errors_detail"]
    assert json.loads(written["data/metrics/etl_runs_latest.json"])["runs"][NAME]["errors_detail"] == summary["errors_detail"]
    says_nothing_of_it(*written.values(), caplog.text, *as_logged(caplog))  # no file the run wrote, nor anything captured, holds the address or the key


def test_a_wait_the_budget_of_the_run_cannot_pay_is_a_refusal_and_its_line_says_the_seconds(monkeypatch: pytest.MonkeyPatch, _no_wait: list[int], caplog: pytest.LogCaptureFixture) -> None:
    """T-416. The waits of a run are bounded: a 429 whose wait does not fit in what is left of the budget is the refusal it was, waited not and asked not
    again. The refusal says the status and no more, so it would not say why no wait came: one line says it, with the seconds the portal asked and the
    seconds left. The address is in the answer, this one as every one, and in nothing that comes out of the run."""
    monkeypatch.setattr(portal, "PORTAL_WAIT_BUDGET_SECONDS", 60)  # one wait of sixty spends the budget: the next 429 cannot be waited
    etl = _PagingToyPortal(a_rate_limit(), answer(200), a_rate_limit())

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert portal.run_portal(etl) == 1

    said = "PortalRefusedError: HTTP 429, the site refuses automated reads"
    assert len(etl.session.asked) == 3  # the first request waited and was answered; the second was refused, and nothing was asked after it
    assert _no_wait == [60]
    assert s.loud(caplog, LOGGER) == [s.Said("WARNING", THE_WAIT, False), s.Said("WARNING", THE_WAIT_NOT_MADE, False)] + [  # the wait, the one the run could not make, and the two lines of the failure
        s.Said("ERROR", f"extract failed after 1 attempt: {said}", False),
        s.Said("ERROR", f"{PORTAL} failed: ETLError: ETL process '{NAME}' failed: {said}", False),
    ]

    summary = json.loads((etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))
    detail, *others = summary["errors_detail"]
    assert not others and (detail["message"], detail["type"]) == (said, "PortalRefusedError")  # the record names the class and says the status
    assert functions_in(detail["stack_trace"])[-2:] == ["extract", "get"]  # raised where every refusal is, in get

    root = Path(get_settings().project_root)
    written = {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8", errors="replace") for path in sorted(root.rglob("*")) if path.is_file()}
    says_nothing_of_it(*written.values(), caplog.text, *as_logged(caplog))


def test_an_export_that_is_unavailable_is_logged_with_its_status_and_the_results_page_is_read(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """GVA Oberta answers 5xx to its export twice: the ETL warns and reads the results page, as before. The warning quoted the error, whose
    message held the address of the export."""
    monkeypatch.setattr(gva, "GVA_SEARCH_URL", f"https://{HOST}/grants")  # the portal is asked nowhere: its address is a made-up one here too
    page = (Path(__file__).parent / "fixtures" / "gva_oberta_search.html").read_text(encoding="utf-8")
    etl = gva.GvaSubvencionesETL()
    etl.request_delay_seconds = 0
    etl.session = _Session(a_server_error(), a_server_error(), answer(200, page.encode("utf-8")))

    with caplog.at_level(logging.WARNING, logger=GVA_LOGGER):
        records = etl.extract()

    assert len(records) == 3  # the records of the results page, as before
    assert len(etl.session.asked) == ATTEMPTS + 1
    assert [line.message for line in s.loud(caplog, GVA_LOGGER)] == [f"Attempt {attempt}/{ATTEMPTS} got HTTP 503" for attempt in (1, 2)] + [f"GVA Oberta export unavailable (PortalUnavailableError: unreachable after {ATTEMPTS} attempts: HTTP 503); reading the results page"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))
