"""Tests for the Microsoft Learn credentials ETL."""

from __future__ import annotations

import datetime
import json
import logging
from pathlib import Path
from typing import Any

import pytest
import requests

from src.config.settings import get_settings
from src.etl.base import ETLError  # What BaseETL.run() raises once a stage has used its retries
from src.etl.courses import ms_applied_skills_etl as ms
from src.etl.courses.ms_applied_skills_etl import MsAppliedSkillsETL
from src.exceptions.base import error_text
from Tests.etl import etl_log_types_support as s
from Tests.etl.clocks import madrid_clock, utc_clock


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """Send every BaseETL write (data, checkpoints, circuit breaker, run summaries) to tmp_path instead of the real data/."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    yield


class _Response:
    """Minimal response double for requests.get."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        """Simulate a successful HTTP response."""

    def json(self) -> dict[str, Any]:
        """Return the mocked Microsoft Learn catalog payload."""
        return self._payload


def _warning(body: str, closing: str = "To earn this credential, learners build a chat bot.") -> str:
    """A description that opens with the warning box the catalog puts on a retired credential."""
    return f'<div class="WARNING">\n<p>Warning</p>\n<p>{body}</p>\n</div>\n<p>{closing}</p>\n'


CURRENT_DESCRIPTION = "<p>As a candidate for this certification, you:</p>\n<ul>\n<li>Design solutions.</li>\n<li>Administer resources.</li>\n</ul>\n"
LEGACY_DESCRIPTION = "<div><strong>This version of the certification is no longer available. If you have this version of the certification, you will automatically be granted the latest version of the certification.<br/><br/>You only have to renew the newer version.</strong></div>"
RELATED_EXAMS_NOTE = (
    "<p>As a candidate for this certification, you administer Windows Server.</p>\n"
    '<div class="NOTE">\n<p>Note</p>\n<p>Related exams Exam <a href="/credentials/certifications/exams/az-800/">AZ-800</a> and '
    'Exam <a href="/credentials/certifications/exams/az-801/">AZ-801</a> were retired on September 30, 2026. You can view the replacement exam.</p>\n</div>\n'
)


def test_extract_includes_applied_skills_and_certifications(monkeypatch) -> None:
    """Certifications should be retained instead of only extracting appliedSkills."""
    payload = {
        "appliedSkills": [
            {
                "title": "Microsoft Applied Skills: Build an app",
                "url": "https://learn.microsoft.com/en-us/credentials/applied-skills/build-app/",
            }
        ],
        "certifications": [
            {
                "title": "Microsoft Certified: Azure Developer Associate",
                "url": "https://learn.microsoft.com/en-us/credentials/certifications/azure-developer/",
                "type": "cert",
                "subtitle": "Validate Azure development skills",
            }
        ],
    }

    def fake_get(url: str, timeout: int) -> _Response:
        assert timeout == 30
        assert url == "https://learn.microsoft.com/api/catalog/"
        return _Response(payload)

    monkeypatch.setattr("src.etl.courses.ms_applied_skills_etl.requests.get", fake_get)

    etl = MsAppliedSkillsETL()
    extracted = etl.extract()

    assert [item["title"] for item in extracted] == [
        "Microsoft Applied Skills: Build an app",
        "Microsoft Certified: Azure Developer Associate",
    ]
    assert etl.metrics.records_extracted == 2


def test_transform_preserves_certification_metadata() -> None:
    """Certification catalog records should transform into loadable course models."""
    etl = MsAppliedSkillsETL()

    transformed = etl.transform(
        [
            {
                "title": "Microsoft Certified: Azure Developer Associate",
                "url": "https://learn.microsoft.com/en-us/credentials/certifications/azure-developer/",
                "type": "cert",
                "subtitle": "Validate Azure development skills",
                "levels": ["intermediate"],
                "roles": ["developer"],
            }
        ]
    )

    assert len(transformed) == 1
    certification = transformed[0]
    assert certification.title == "Microsoft Certified: Azure Developer Associate"
    assert certification.description == "Validate Azure development skills"
    assert certification.category == "cert"
    assert certification.level == "Intermediate"
    assert certification.roles == ["developer"]


# --- Retirement notice -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        pytest.param(_warning("This certification, related exam, and renewal assessments was retired on June 30, 2026. You will no longer be able to earn or renew it."), (True, "2026-06-30"), id="retired-with-date"),
        pytest.param(_warning("This Applied Skills assessment has been retired. Explore other Applied Skills to keep building your skills."), (True, None), id="retired-without-date"),
        pytest.param(_warning("This certification and the renewal assessment are retired."), (True, None), id="renewal-retired-without-date"),
        pytest.param(CURRENT_DESCRIPTION, (False, None), id="current"),
        pytest.param("", (False, None), id="empty"),
        pytest.param(None, (False, None), id="none"),
    ],
)
def test_retirement_notice(description: str | None, expected: tuple[bool, str | None]) -> None:
    """A retired credential is told by its notice, with the date when the notice has one."""
    assert ms.retirement_notice(description) == expected


def test_retirement_notice_is_read_at_the_end_of_the_description() -> None:
    """The catalog also appends the warning box after the description of the credential."""
    description = "<p>As a candidate for this certification, you aspire to understand customer engagement apps.</p>\n<p>It is not a prerequisite for any of them.</p>\n" + _warning("This certification is retired.", closing="")

    assert ms.retirement_notice(description) == (True, None)


def test_superseded_version_is_retired() -> None:
    assert ms.retirement_notice(LEGACY_DESCRIPTION) == (True, None)


def test_retired_exams_do_not_retire_the_credential() -> None:
    """A note about the exams of a credential that is still current is not a retirement notice."""
    assert ms.retirement_notice(RELATED_EXAMS_NOTE) == (False, None)


def test_announced_retirement_counts_from_the_day_after_the_date() -> None:
    description = _warning("This certification, related exam, and renewal assessments will be retired on February 1, 2027.")

    announced = ms.retirement_notice(description, today=datetime.date(2027, 1, 31))
    due = ms.retirement_notice(description, today=datetime.date(2027, 2, 1))
    retired = ms.retirement_notice(description, today=datetime.date(2027, 2, 2))

    assert announced == (False, "2027-02-01")
    assert due == (False, "2027-02-01")
    assert retired == (True, "2027-02-01")


def test_notice_date_that_cannot_be_read_leaves_the_credential_retired_without_one() -> None:
    assert ms.retirement_notice(_warning("This certification was retired on Jun 30, 2026.")) == (True, None)


def test_transform_stores_the_description_as_plain_text() -> None:
    etl = MsAppliedSkillsETL()

    (skill,) = etl.transform([{"title": "Microsoft Certified: Fabric Analyst", "url": "https://learn.microsoft.com/en-us/credentials/certifications/fabric-analyst/", "type": "cert", "summary": CURRENT_DESCRIPTION}])

    assert skill.description == "As a candidate for this certification, you: Design solutions. Administer resources."
    assert "<" not in skill.description


def test_load_writes_the_retirement_fields_of_every_record(tmp_path: Path) -> None:
    etl = MsAppliedSkillsETL()
    records = [
        {"title": "Microsoft Certified: Power Platform Functional Consultant Associate", "url": "https://learn.microsoft.com/en-us/credentials/certifications/power-platform-functional-consultant-associate/", "type": "cert", "summary": _warning("This certification, related exam, and renewal assessments was retired on August 31, 2026.")},
        {"title": "Microsoft Certified: Azure Developer Associate (Legacy)", "url": "https://learn.microsoft.com/en-us/credentials/certifications/azure-developer-legacy/", "type": "cert", "summary": LEGACY_DESCRIPTION},
        {"title": "Microsoft Certified: Azure Solutions Architect Expert", "url": "https://learn.microsoft.com/en-us/credentials/certifications/azure-solutions-architect/", "type": "cert", "summary": CURRENT_DESCRIPTION},
        {"title": "Microsoft Applied Skills: Create an AI agent", "url": "https://learn.microsoft.com/en-us/credentials/applied-skills/create-ai-agent/", "summary": _warning("This Applied Skills assessment has been retired. Explore other Applied Skills to keep building your skills.")},
    ]

    etl.load(etl.transform(records))

    written = json.loads((tmp_path / "data" / "courses" / "ms_applied_skills.json").read_text(encoding="utf-8"))
    assert [(row["retired"], row["retirement_date"]) for row in written] == [(True, "2026-08-31"), (True, None), (False, None), (True, None)]
    assert all("<" not in row["description"] for row in written)
    assert etl.output_file == tmp_path / "data" / "courses" / "ms_applied_skills.json"


# --- What is said of a request that failed (T-410, points 3 and 5) ------------------------------------------------
#
# The two handlers of a failed request say of the error its class and, for an error status, the status: never its message,
# which repeats the address that was asked for, a key in it included. A local error keeps its class and its message. Whether
# the run fails does not change.

KEYED_CATALOG = "https://example.invalid/catalog?key=NOT-A-REAL-KEY"  # a made-up address and key: no service is asked


def _get_raising(error: Exception):
    """``requests.get`` raising ``error``."""

    def get(url, timeout):
        raise error

    return get


def _get_answering(response):
    """``requests.get`` answering with ``response``."""

    def get(url, timeout):
        return response

    return get


class _BodyThatIsNotJSON:
    """A 200 whose body is not JSON: ``json()`` raises the error ``requests`` raises for it."""

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        raise requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)


@pytest.mark.parametrize(
    ("get", "line", "said"),
    [
        (lambda: _get_raising(s.http_error(KEYED_CATALOG, status=503)), "HTTP error fetching Microsoft Learn catalog", "HTTPError 503"),
        (lambda: _get_raising(s.http_error(KEYED_CATALOG, kind=requests.ConnectionError)), "Unexpected error fetching Microsoft Learn catalog", "ConnectionError"),
        (lambda: _get_answering(_BodyThatIsNotJSON()), "Unexpected error fetching Microsoft Learn catalog", "JSONDecodeError"),  # an error of requests itself: its class alone
    ],
    ids=["an error status", "no answer", "a body that is not JSON"],
)
def test_a_failed_request_is_logged_by_its_class_and_its_status_never_by_its_address_and_is_raised_as_before(monkeypatch, caplog, get, line, said):
    """The catalog is asked for at a made-up address that carries a key; the two handlers say what error_text says and raise."""
    monkeypatch.setattr(ms.requests, "get", get())
    etl = MsAppliedSkillsETL()

    with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(requests.RequestException):
        etl.extract()

    assert s.loud(caplog, etl.logger.name) == [s.Said("ERROR", f"{line}: {said}", False)]
    assert etl.metrics.error_count == 1


def test_through_a_run_the_record_says_the_class_and_the_status_and_the_previous_file_stays(monkeypatch):
    """A failed request ends the run as before; the summary of the run says of the error what error_text says."""
    monkeypatch.setattr(ms.requests, "get", _get_raising(s.http_error(KEYED_CATALOG, status=503)))
    etl = MsAppliedSkillsETL()
    etl.max_retries = 0  # one attempt of the stage, so nobody waits before a retry
    etl.output_file.parent.mkdir(parents=True)
    etl.output_file.write_text('[{"title": "Kept"}]', encoding="utf-8")

    with pytest.raises(ETLError, match="ms_applied_skills_etl"):
        etl.run()

    summary = json.loads((Path(etl.output_dir) / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert (summary["success"], summary["status"]) == (False, "failed")
    assert [(detail["type"], detail["message"]) for detail in summary["errors_detail"]] == [("HTTPError", "HTTPError 503")]
    assert "example.invalid" not in json.dumps(summary) and "NOT-A-REAL-KEY" not in json.dumps(summary)
    assert etl.output_file.read_text(encoding="utf-8") == '[{"title": "Kept"}]'


CUT = b'[{"title": "Kept from the run bef'  # cut where a run died while writing: not JSON


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


def test_an_etl_built_over_a_file_of_the_run_before_that_cannot_be_read_ends_with_error_before_any_run(tmp_path, caplog):
    """T-496. The ETL reads the file of the run before as it is built, to keep when each credential was first detected. The file was cut where a run died. Until 2026-12-09 a line of warning answered an empty state, and the next run wrote the file again with the credentials of that run alone: every instant of detection of the runs before was lost, and the run ended well. The building ends with ``ETLError``, and the file stays byte for byte."""
    output_file = tmp_path / "data" / "courses" / "ms_applied_skills.json"
    output_file.parent.mkdir(parents=True)
    output_file.write_bytes(CUT)
    reason = f"The file of the run before could not be read whole (JSONDecodeError: {_what_the_decoder_says(CUT.decode())}): the run ends here and leaves the file as it is"

    with caplog.at_level(logging.WARNING, logger=ms.logger.name):
        with pytest.raises(ETLError) as caught:
            MsAppliedSkillsETL()

    assert error_text(caught.value) == f"ETLError: {reason}"
    assert output_file.read_bytes() == CUT
    assert s.loud(caplog, ms.logger.name) == [s.Said("ERROR", reason, False)]


# --- The stamps of a credential name their zone (T-409) ------------------------------------------------------------------
#
# ``first_detected_at`` of a credential already known is read from the file of the run before whatever way it says the
# instant (``…+00:00``, ``…Z`` or without a zone: all three are UTC): the field of the model reads every form. Every record
# is built again on each run, and every stamp the file carries ends with ``+00:00``.

PLAIN = "2026-11-20T10:00:00.123456"  # as a run wrote a stamp before the zone
ZONED = "2026-11-20T10:00:00.123456+00:00"
ZULU = "2026-11-20T10:00:00.123456Z"
DETECTED = datetime.datetime(2026, 11, 20, 10, 0, 0, 123456, tzinfo=datetime.UTC)
FROZEN = datetime.datetime(2026, 12, 6, 17, 5, tzinfo=datetime.UTC)  # 18:05 in Madrid in December: what the clock of the ETL answers
STAMPS = ("created_at", "scraped_at", "first_detected_at")
CREDENTIAL = "https://example.invalid/credentials/"  # a made-up address: no site is asked
KNOWN = [f"{CREDENTIAL}zoned", f"{CREDENTIAL}plain", f"{CREDENTIAL}zulu"]
NEW = f"{CREDENTIAL}new"


class _ClockModule:
    """What the module sees as the ``datetime`` module: its class is the clock given; ``date`` and ``UTC`` are the real ones."""

    def __init__(self, clock) -> None:
        self.datetime = clock(FROZEN)
        self.date = datetime.date
        self.UTC = datetime.UTC


@pytest.mark.parametrize("clock", [madrid_clock, utc_clock], ids=["under Madrid's clock", "under UTC's clock"])
def test_the_file_names_the_zone_of_every_stamp_and_keeps_the_detection_instants(tmp_path, monkeypatch, clock) -> None:
    """The file of the run before says one instant three ways. A credential known keeps the instant it was detected; a new one takes the clock of the run."""
    output_file = tmp_path / "data" / "courses" / "ms_applied_skills.json"
    output_file.parent.mkdir(parents=True)
    output_file.write_text(json.dumps([{"title": title, "url": url, "first_detected_at": stamp} for title, url, stamp in zip(("Zoned", "Plain", "Zulu"), KNOWN, (ZONED, PLAIN, ZULU))]), encoding="utf-8")
    monkeypatch.setattr(ms.requests, "get", _get_answering(_Response({"appliedSkills": [{"title": title, "url": url} for title, url in zip(("Zoned", "Plain", "Zulu", "New"), (*KNOWN, NEW))], "certifications": []})))
    monkeypatch.setattr(ms, "datetime", _ClockModule(clock))
    etl = MsAppliedSkillsETL()  # built after the file of the run before: it reads it as it is built
    etl.max_retries = 0

    etl.run()

    saved = {row["url"]: row for row in json.loads(output_file.read_text(encoding="utf-8"))}
    assert [saved[url]["first_detected_at"] for url in (*KNOWN, NEW)] == [ZONED, ZONED, ZONED, "2026-12-06T17:05:00+00:00"]  # the same texts under both clocks
    assert all(row[stamp].endswith("+00:00") for row in saved.values() for stamp in STAMPS), "every stamp of the file written names its zone"
    assert datetime.datetime.fromisoformat(saved[KNOWN[1]]["first_detected_at"]) == DETECTED
    assert datetime.datetime.fromisoformat(saved[NEW]["first_detected_at"]) == FROZEN
