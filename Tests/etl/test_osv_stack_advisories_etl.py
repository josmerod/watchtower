"""Unit tests for the OSV stack advisories ETL + Security tab section (T-091).

Covers the CVSS scoring helpers, the >=HIGH severity filter, fixed-version
extraction (SEMVER/ECOSYSTEM/GIT ranges), GHSA/PYSEC dedupe, pagination and
per-service resilience (one failing service never kills the run), the saved
envelope shape and the tab's OSV companion card (calm state, hits, absent
file). A run that reads nothing (every service failed, or none yielded an
advisory) ends with an error and keeps the previous file (T-362 / T-363).
What the lines say of a request that failed is read too (T-410): the class of
the error and its status, never the address that was asked for.
Fixtures only — no live network; every file assertion runs against
``tmp_path``.
"""

import json
import logging
from pathlib import Path
from typing import Any

import pytest
import requests
import tenacity

from src.alerts import rules_store
from src.etl.security import osv_stack_advisories_etl as etl
from src.utils import retry
from src.web.dashboard.components import security_tab
from Tests.etl import etl_log_types_support as s

# first.org specification examples / NVD-published base scores.
_V3_KNOWN = [
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", 9.8),
    ("CVSS:3.1/AV:N/AC:L/PR:H/UI:N/S:U/C:H/I:H/A:H", 7.2),
    ("CVSS:3.1/AV:N/AC:L/PR:H/UI:N/S:C/C:H/I:H/A:H", 9.1),
    ("CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:U/C:H/I:N/A:N", 6.5),
    ("CVSS:3.1/AV:L/AC:H/PR:H/UI:R/S:U/C:L/I:N/A:N", 1.8),
]


def _advisory(
    advisory_id: str,
    severity: str = "HIGH",
    cvss: str | None = None,
    cvss_type: str = "CVSS_V3",
    fixed: str | None = "2.28.1",
    range_type: str = "SEMVER",
    published: str = "2026-07-22T22:23:29Z",
    aliases: list[str] | None = None,
    summary: str = "RCE in workflow node",
) -> dict:
    """Build one raw OSV advisory shaped like the query API response."""
    raw: dict = {
        "id": advisory_id,
        "summary": summary,
        "published": published,
        "database_specific": {"severity": severity} if severity else {},
    }
    if cvss:
        raw["severity"] = [{"type": cvss_type, "score": cvss}]
    if aliases is not None:
        raw["aliases"] = aliases
    if fixed is not None:
        raw["affected"] = [{"ranges": [{"type": range_type, "events": [{"introduced": "0"}, {"fixed": fixed}]}]}]
    return raw


class TestCvssScoring:
    """The CVSS v3.1 calculator reproduces published scores."""

    def test_known_vectors(self):
        for vector, expected in _V3_KNOWN:
            assert etl._cvss_v3_base_score(vector) == expected, vector

    def test_malformed_vectors_return_none(self):
        assert etl._cvss_v3_base_score("") is None
        assert etl._cvss_v3_base_score("CVSS:3.1/AV:N") is None
        assert etl._cvss_v3_base_score("CVSS:3.1/AV:X/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H") is None

    def test_band_thresholds(self):
        assert etl._band_from_score(9.8) == "CRITICAL"
        assert etl._band_from_score(9.0) == "CRITICAL"
        assert etl._band_from_score(8.9) == "HIGH"
        assert etl._band_from_score(7.0) == "HIGH"
        assert etl._band_from_score(6.9) == "MODERATE"
        assert etl._band_from_score(3.1) == "LOW"

    def test_v4_approximation_band_only(self):
        # immich CVE-2025-43856 vector (NVD: High) — approximated onto the v3 formula.
        score = etl._cvss_v4_approx_score("CVSS:4.0/AV:N/AC:L/AT:P/PR:L/UI:A/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N")
        assert score is not None and 7.0 <= score < 9.0
        assert etl._cvss_v4_approx_score("CVSS:4.0/AV:N/AC:L/PR:N/UI:N/VC:L/VI:N/VA:N") is not None
        assert etl._cvss_v4_approx_score("CVSS:4.0/PR:N") is None


class TestSeverityFilter:
    """advisory_severity precedence and the >=HIGH floor in normalize_advisory."""

    def test_exact_cvss_vector_wins_over_database_specific(self):
        band, score, source = etl.advisory_severity(_advisory("GHSA-1", severity="HIGH", cvss="CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:U/C:H/I:N/A:N"))
        assert (band, score, source) == ("MODERATE", 6.5, "cvss_v3")

    def test_database_specific_string_when_no_vector(self):
        band, score, source = etl.advisory_severity(_advisory("GHSA-2", severity="CRITICAL"))
        assert (band, score, source) == ("CRITICAL", None, "database_specific")

    def test_medium_normalizes_to_moderate(self):
        band, _, _ = etl.advisory_severity(_advisory("GHSA-3", severity="MEDIUM"))
        assert band == "MODERATE"

    def test_v4_only_falls_back_to_approximation(self):
        band, score, source = etl.advisory_severity(_advisory("CVE-1", severity="", cvss="CVSS:4.0/AV:N/AC:L/AT:P/PR:L/UI:A/VC:H/VI:H/VA:H", cvss_type="CVSS_V4"))
        assert (band, source) == ("HIGH", "cvss_v4_approx")
        assert score is None

    def test_normalize_keeps_high_and_critical_drops_below(self):
        assert etl.normalize_advisory(_advisory("GHSA-4", severity="HIGH")) is not None
        assert etl.normalize_advisory(_advisory("GHSA-5", severity="CRITICAL")) is not None
        assert etl.normalize_advisory(_advisory("GHSA-6", severity="MODERATE")) is None
        assert etl.normalize_advisory(_advisory("GHSA-7", severity="LOW")) is None
        assert etl.normalize_advisory({"id": "GHSA-8"}) is None  # ungradeable
        assert etl.normalize_advisory({"summary": "no id"}) is None

    def test_normalize_record_shape(self):
        advisory = etl.normalize_advisory(_advisory("GHSA-9", severity="HIGH", fixed="2.28.1", published="2026-07-22T22:23:29Z"))
        assert advisory == {
            "id": "GHSA-9",
            "summary": "RCE in workflow node",
            "severity": "HIGH",
            "cvss_score": None,
            "severity_source": "database_specific",
            "fixed_in": "2.28.1",
            "published": "2026-07-22",
            "url": "https://osv.dev/vulnerability/GHSA-9",
        }

    def test_empty_summary_falls_back_to_details_snippet(self):
        raw = _advisory("CVE-9", severity="HIGH", summary="")
        raw["details"] = "Jellyfin  allows  remote\n\nattackers to read arbitrary files."
        advisory = etl.normalize_advisory(raw)
        assert advisory is not None and advisory["summary"] == "Jellyfin allows remote attackers to read arbitrary files."


class TestFixedVersionExtraction:
    """Fixed-version extraction across SEMVER/ECOSYSTEM/GIT range shapes."""

    def test_ecosystem_range_plain_version(self):
        raw = {"affected": [{"ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "2025.02"}, {"fixed": "2026.01"}]}]}]}
        assert etl.extract_fixed_version(raw) == "2026.01"

    def test_git_range_prefers_extracted_events_over_shas(self):
        sha = "f659ef4b7aeb20f2fe433abb7fc6f7b4d95bb0ea"  # pragma: allowlist secret - public immich commit SHA fixture
        raw = {"affected": [{"ranges": [{"type": "GIT", "events": [{"introduced": "0"}, {"fixed": sha}], "database_specific": {"extracted_events": [{"introduced": "0"}, {"fixed": "2.5.0"}]}}]}]}
        assert etl.extract_fixed_version(raw) == "2.5.0"

    def test_latest_version_wins(self):
        raw = {"affected": [{"ranges": [{"type": "SEMVER", "events": [{"fixed": "2.28.9"}, {"fixed": "2.28.10"}, {"fixed": "2.9.0"}]}]}]}
        assert etl.extract_fixed_version(raw) == "2.28.10"

    def test_no_ranges_or_only_shas_yield_empty(self):
        assert etl.extract_fixed_version({}) == ""
        assert etl.extract_fixed_version({"affected": [{"ranges": [{"type": "GIT", "events": [{"fixed": "f659ef4b7aeb20f2fe433abb7fc6f7b4d95bb0ea"}]}]}]}) == ""  # pragma: allowlist secret - fixture SHA


class TestNormalizeAdvisories:
    """Dedupe, ordering and the per-service cap."""

    def test_duplicate_ghsa_pysec_records_collapse_on_cve_alias(self):
        ghsa = _advisory("GHSA-aa", severity="HIGH", fixed="2.28.1", aliases=["CVE-2026-1111"])
        pysec = _advisory("PYSEC-2026-1", severity="HIGH", fixed=None, aliases=["CVE-2026-1111"])
        assert len(etl.normalize_advisories([ghsa, pysec])) == 1
        assert len(etl.normalize_advisories([pysec, ghsa])) == 1

    def test_cap_at_limit_newest_first(self):
        raws = [_advisory(f"GHSA-{i:03d}", severity="HIGH", published=f"2026-{(i % 12) + 1:02d}-01T00:00:00Z") for i in range(15)]
        kept = etl.normalize_advisories(raws)
        assert len(kept) == etl.ADVISORIES_PER_SERVICE
        dates = [a["published"] for a in kept]
        assert dates == sorted(dates, reverse=True)

    def test_below_floor_records_are_dropped(self):
        kept = etl.normalize_advisories([_advisory("GHSA-100", severity="MODERATE"), _advisory("GHSA-101", severity="HIGH")])
        assert [a["id"] for a in kept] == ["GHSA-101"]


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class TestFetchAndCollect:
    """OSV query pagination + per-service resilience with stubbed transport."""

    def test_pagination_follows_next_page_token(self, monkeypatch):
        pages = [
            {"vulns": [_advisory("GHSA-a", severity="HIGH")], "next_page_token": "p2"},
            {"vulns": [_advisory("GHSA-b", severity="HIGH")], "next_page_token": "p3"},
            {"vulns": [_advisory("GHSA-c", severity="HIGH")]},  # MAX_PAGES stops after page 3 even with a token
        ]
        seen_tokens: list[str] = []

        def fake_post(url, json=None, headers=None, timeout=None):
            token = (json or {}).get("page_token", "")
            seen_tokens.append(token)
            return _FakeResponse(pages[len(seen_tokens) - 1])

        monkeypatch.setattr(etl.requests, "post", fake_post)
        vulns = etl.fetch_raw_advisories({"name": "n8n", "ecosystem": "npm"})
        assert [v["id"] for v in vulns] == ["GHSA-a", "GHSA-b", "GHSA-c"]
        assert seen_tokens == ["", "p2", "p3"]

    def test_one_service_failing_does_not_kill_the_run(self, monkeypatch, tmp_path):
        monkeypatch.setattr(etl, "SERVICE_DELAY_SECONDS", 0)

        def flaky_fetch_raw(package):
            if package["name"] == "n8n":
                raise requests.ConnectionError("OSV down")
            return [_advisory(f"GHSA-{package['ecosystem']}", severity="HIGH")]

        monkeypatch.setattr(etl, "fetch_raw_advisories", flaky_fetch_raw)
        services, ok_count = etl.collect_stack_advisories()
        assert ok_count == 3  # HA, immich, jellyfin answered; n8n failed
        n8n_group = next(s for s in services if s["repo"] == "n8n-io/n8n")
        assert n8n_group["advisories"] == [] and n8n_group["fetch_error"] is True
        assert etl.total_advisories(services) == 3

    def test_only_wired_services_are_queried(self, monkeypatch):
        queried: list[str] = []
        original = etl.fetch_service_advisories

        def spy(repo_cfg):
            queried.append(etl.repo_key(repo_cfg))
            return original(repo_cfg)

        monkeypatch.setattr(etl, "fetch_service_advisories", spy)
        monkeypatch.setattr(etl, "SERVICE_DELAY_SECONDS", 0)
        monkeypatch.setattr(etl, "_osv_query_page", lambda package, page_token="": {"vulns": []})
        services, ok_count = etl.collect_stack_advisories()
        assert queried == ["n8n-io/n8n", "home-assistant/core", "immich-app/immich", "jellyfin/jellyfin"]
        assert ok_count == 4
        assert all(set(s) == {"repo", "service_label", "advisories"} for s in services)


class TestSaveEnvelope:
    """save_stack_advisories writes the envelope the tab loader expects."""

    def test_save_writes_envelope_and_snapshot(self, tmp_path, monkeypatch):
        monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
        services = [{"repo": "n8n-io/n8n", "service_label": "n8n", "advisories": [{"id": "GHSA-1"}, {"id": "GHSA-2"}]}, {"repo": "jellyfin/jellyfin", "service_label": "jellyfin", "advisories": []}]
        assert etl.save_stack_advisories(services) is True

        data_dir = tmp_path / "data" / "security"
        payload = json.loads((data_dir / "osv_stack_latest.json").read_text(encoding="utf-8"))
        assert set(payload) == {"generated_at", "services", "total_advisories"}
        assert payload["services"] == services
        assert payload["total_advisories"] == 2
        assert payload["generated_at"]
        snapshots = [p for p in data_dir.iterdir() if p.name.startswith("osv_stack_") and p.name != "osv_stack_latest.json"]
        assert len(snapshots) == 1

    def test_all_services_failed_keeps_previous_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
        data_dir = tmp_path / "data" / "security"
        data_dir.mkdir(parents=True)
        (data_dir / "osv_stack_latest.json").write_text('{"generated_at": "old", "services": [], "total_advisories": 0}', encoding="utf-8")

        failed = [{"repo": "n8n-io/n8n", "service_label": "n8n", "advisories": [], "fetch_error": True}]
        assert etl.save_stack_advisories(failed) is False
        assert '"old"' in (data_dir / "osv_stack_latest.json").read_text(encoding="utf-8")

    def test_main_saves_and_survives_fetch_failure(self, tmp_path, monkeypatch):
        monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
        monkeypatch.setattr(etl, "SERVICE_DELAY_SECONDS", 0)

        def fake_collect():
            return [{"repo": "n8n-io/n8n", "service_label": "n8n", "advisories": [etl.normalize_advisory(_advisory("GHSA-z", severity="CRITICAL"))]}], 1

        monkeypatch.setattr(etl, "collect_stack_advisories", fake_collect)
        etl.main()
        payload = json.loads((tmp_path / "data" / "security" / "osv_stack_latest.json").read_text(encoding="utf-8"))
        assert payload["total_advisories"] == 1
        assert payload["services"][0]["advisories"][0]["id"] == "GHSA-z"


# --- The run (T-362 / T-363): a run that reads nothing ends it ---

# Every wired service, in the order the run asks them.
WIRED = [etl.repo_key(cfg) for cfg in etl.STACK_REPOS if etl.repo_key(cfg) in etl.OSV_SERVICE_MAP]
_PACKAGE_OF = {service["package_name"]: key for key, service in etl.OSV_SERVICE_MAP.items()}
# The file of the last good run, as bytes: it must come out of a failed run untouched.
PREVIOUS = b'{"generated_at": "2026-11-01T00:00:00+00:00", "services": [{"repo": "n8n-io/n8n", "service_label": "n8n", "advisories": [{"id": "GHSA-old"}]}], "total_advisories": 1}'


def _osv_answers(monkeypatch, answers: dict[str, Any]) -> list[str]:
    """Replace the OSV query: ``answers`` maps each service to what its query returns or raises. Returns the services asked, one entry per attempt."""
    asked: list[str] = []

    def fake_post(url, json=None, headers=None, timeout=None):
        key = _PACKAGE_OF[json["package"]["name"]]  # the query body is {"package": {"name", "ecosystem"}}
        asked.append(key)
        answer = answers[key]
        if isinstance(answer, Exception):
            raise answer
        return _FakeResponse(answer)

    monkeypatch.setattr(etl.requests, "post", fake_post)
    return asked


def _previous_output(root: Path) -> Path:
    """Write the file of the last good run under ``root`` and return its path."""
    data_dir = root / "data" / "security"
    data_dir.mkdir(parents=True)
    previous = data_dir / "osv_stack_latest.json"
    previous.write_bytes(PREVIOUS)
    return previous


def _nothing_new_was_written(previous: Path) -> bool:
    """The folder of the previous file holds it alone, unchanged."""
    return previous.read_bytes() == PREVIOUS and [path.name for path in previous.parent.iterdir()] == ["osv_stack_latest.json"]


@pytest.fixture()
def run_root(monkeypatch, tmp_path) -> Path:
    """A run of ``main()`` under ``tmp_path``, at no pace, that resolves no alert rule.

    ``stack_cves`` (imported for ``repo_key``) shares ``rules_store``, which resolves ``data/alerts/rules.json``
    through its own ``get_project_root`` import: patching the ETL's root would not isolate it, so the rule file
    is forbidden instead.
    """

    def no_rule_file(*args, **kwargs):
        pytest.fail("the run resolved the real alert rule file")

    monkeypatch.setattr(rules_store, "default_rules_file", no_rule_file)
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl, "SERVICE_DELAY_SECONDS", 0)
    return tmp_path


class TestRunFailsWhenNothingIsRead:
    """The run ends with an error when nothing could be read; a run that reads something writes what it wrote before."""

    def test_a_run_that_reads_advisories_saves_the_envelope(self, monkeypatch, run_root):
        """A good run writes what it wrote before: one envelope, one snapshot, the services in registry order."""
        _osv_answers(monkeypatch, {key: {"vulns": [_advisory(f"GHSA-{index}", severity="HIGH")]} for index, key in enumerate(WIRED)})

        etl.main()

        payload = json.loads((run_root / "data" / "security" / "osv_stack_latest.json").read_text(encoding="utf-8"))
        assert payload["total_advisories"] == len(WIRED) == 4
        assert [group["repo"] for group in payload["services"]] == WIRED and all("fetch_error" not in group for group in payload["services"])
        (snapshot,) = [path for path in (run_root / "data" / "security").iterdir() if path.name != "osv_stack_latest.json"]
        assert json.loads(snapshot.read_text(encoding="utf-8")) == payload

    def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(self, monkeypatch, run_root):
        """OSV answers no service: four attempts each (1 + 3 retries), then the run ends with the file of the last good run still there."""
        previous = _previous_output(run_root)
        monkeypatch.setattr(etl._osv_query_page.retry, "wait", tenacity.wait_none())  # the shared policy waits between attempts; not here
        asked = _osv_answers(monkeypatch, {key: requests.ConnectionError("OSV down") for key in WIRED})

        with pytest.raises(RuntimeError, match="read nothing") as caught:
            etl.main()

        assert asked == [key for key in WIRED for _ in range(4)]  # every service, four attempts each
        assert "0/4 wired services answered" in str(caught.value)
        assert _nothing_new_was_written(previous)

    def test_a_source_without_advisories_fails_the_run_and_keeps_the_previous_file(self, monkeypatch, run_root):
        """Every service answers a well-formed page that holds no advisory: nothing is read, so nothing is saved."""
        previous = _previous_output(run_root)
        asked = _osv_answers(monkeypatch, {key: {"vulns": []} for key in WIRED})

        with pytest.raises(RuntimeError, match="read nothing"):
            etl.main()

        assert asked == WIRED  # answered, once each
        assert _nothing_new_was_written(previous)

    def test_a_run_where_every_service_failed_or_yielded_nothing_fails(self, monkeypatch, run_root):
        """The edge of the clause: the services that answered hold nothing, so there is nothing to save either."""
        previous = _previous_output(run_root)
        monkeypatch.setattr(etl._osv_query_page.retry, "wait", tenacity.wait_none())
        _osv_answers(monkeypatch, {**{key: requests.ConnectionError("OSV down") for key in WIRED[:3]}, WIRED[3]: {"vulns": []}})

        with pytest.raises(RuntimeError, match="read nothing"):
            etl.main()

        assert _nothing_new_was_written(previous)

    def test_one_service_failing_is_reported_and_the_others_are_saved(self, monkeypatch, run_root):
        """A run of several listings: a service that is down is logged, carries its flag, and the run saves the rest as before."""
        monkeypatch.setattr(etl._osv_query_page.retry, "wait", tenacity.wait_none())
        _osv_answers(monkeypatch, {**{key: {"vulns": [_advisory(f"GHSA-{index}", severity="HIGH")]} for index, key in enumerate(WIRED[1:], start=1)}, WIRED[0]: requests.ConnectionError("OSV down")})

        etl.main()

        payload = json.loads((run_root / "data" / "security" / "osv_stack_latest.json").read_text(encoding="utf-8"))
        assert payload["total_advisories"] == 3
        failed, *answered = payload["services"]
        assert failed["repo"] == WIRED[0] and failed["advisories"] == [] and failed["fetch_error"] is True
        assert all("fetch_error" not in group and group["advisories"] for group in answered)


# --- T-410 (points 3 and 5): what the lines say of a request that failed ----------------------------------
# The message of a request error repeats the whole address that was asked for, and an address can carry a key in its
# query. The lines say of the error what ``error_text`` says: its class and its status, never its message; a local
# error keeps its class and its message. The address here is made up (https://example.invalid/...) and so is its key.
KEYED_OSV = "https://example.invalid/v1/query?key=NOT-A-REAL-KEY"
RUN_LOGGER = "OsvStackAdvisoriesETL"  # the name the module gives its logger
RETRY_LOGGER = retry.logger.name  # the shared retry policy has its own lines: they are read too


class _PageThatCannotBeRead(_FakeResponse):
    """An answer of 200 whose body raises ``error`` when it is read."""

    def __init__(self, error):
        super().__init__({})
        self._error = error

    def json(self):
        raise self._error


def _osv_ending_in(monkeypatch, ending_of: dict[str, Any]) -> list[str]:
    """Replace the OSV query: the query of a service in ``ending_of`` ends in the error its entry makes; any other answers one advisory.

    A request error is raised; a page that cannot be read is answered, and reading it raises. Returns the services asked, one entry per attempt.
    """
    asked: list[str] = []

    def fake_post(url, json=None, headers=None, timeout=None):
        key = _PACKAGE_OF[json["package"]["name"]]
        asked.append(key)
        if key in ending_of:
            error = ending_of[key]()
            if isinstance(error, requests.RequestException):
                raise error
            return _PageThatCannotBeRead(error)
        return _FakeResponse({"vulns": [_advisory(f"GHSA-{key}", severity="HIGH")]})

    monkeypatch.setattr(etl.requests, "post", fake_post)
    return asked


def _asked_at_the_made_up_address(monkeypatch) -> None:
    """The query goes to the made-up address, and the shared policy waits nothing between two attempts."""
    monkeypatch.setattr(etl._osv_query_page.retry, "wait", tenacity.wait_none())
    monkeypatch.setattr(etl, "OSV_QUERY_URL", KEYED_OSV)


def _reading_what_is_loud(caplog) -> None:
    """The lines of the run and the ones of the shared retry policy, from WARNING up: the INFO lines name the address asked for, as they always did."""
    caplog.set_level(logging.WARNING, logger=RUN_LOGGER)
    caplog.set_level(logging.WARNING, logger=RETRY_LOGGER)


def _retry_lines(caplog) -> int:
    return len([record for record in caplog.records if record.name == RETRY_LOGGER])


@pytest.mark.parametrize(
    ("make_error", "said"),
    [
        (lambda: s.http_error(KEYED_OSV, status=503), "HTTPError 503"),
        (lambda: s.http_error(KEYED_OSV, kind=requests.ConnectionError), "ConnectionError"),
        (lambda: requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0), "JSONDecodeError"),
    ],
    ids=["a 503", "no answer", "a page that is not JSON"],
)
def test_the_line_of_a_service_that_could_not_be_queried_names_the_class_of_its_error_and_its_status_never_its_address(monkeypatch, run_root, caplog, make_error, said):
    """One wired service cannot be queried, four attempts as the shared policy asks: its line names the class of the error, and the run saves the other services as before."""
    _asked_at_the_made_up_address(monkeypatch)
    asked = _osv_ending_in(monkeypatch, {WIRED[0]: make_error})
    _reading_what_is_loud(caplog)

    etl.main()

    assert asked[:4] == [WIRED[0]] * 4 and asked[4:] == WIRED[1:]  # four attempts, then the others once each
    assert _retry_lines(caplog) == 3
    assert [line for line in s.loud(caplog, RUN_LOGGER) if line.level == "ERROR"] == [s.Said("ERROR", f"Could not query OSV for {WIRED[0]}: {said}", False)]
    assert "example.invalid" not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text
    payload = json.loads((run_root / "data" / "security" / "osv_stack_latest.json").read_text(encoding="utf-8"))
    failed, *answered = payload["services"]
    assert failed["repo"] == WIRED[0] and failed["advisories"] == [] and failed["fetch_error"] is True
    assert all("fetch_error" not in group and group["advisories"] for group in answered)


def test_the_lines_of_a_run_where_no_service_answers_name_the_class_of_each_error_and_the_run_still_fails(monkeypatch, run_root, caplog):
    """The real flow to the line of ``main``: no service answers, and the run ends with the error that says it read nothing. The previous file stays."""
    previous = _previous_output(run_root)
    _asked_at_the_made_up_address(monkeypatch)
    _osv_ending_in(monkeypatch, {key: (lambda: s.http_error(KEYED_OSV, status=503)) for key in WIRED})
    _reading_what_is_loud(caplog)

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    loud = s.loud(caplog, RUN_LOGGER)
    # One line per service, after its four attempts: the shared policy swallows the first three.
    assert [line for line in loud if line.message.startswith("Could not query OSV")] == [s.Said("ERROR", f"Could not query OSV for {key}: HTTPError 503", False) for key in WIRED]
    assert loud[-1] == s.Said(
        "ERROR", "OSV stack advisories ETL failed: RuntimeError: OSV stack advisories ETL read nothing: 0/4 wired services answered, 0 advisories kept; nothing was saved and the previous file is kept", False
    )
    assert not any(line.traceback for line in loud)
    assert _retry_lines(caplog) == 12
    assert "example.invalid" not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text
    assert _nothing_new_was_written(previous)


def test_the_line_that_closes_a_run_keeps_the_class_and_the_message_of_a_local_error(monkeypatch, run_root, caplog):
    """A page whose body cannot be read ends the run at the first service: the line keeps the class and the message of the error, and the previous file stays."""
    previous = _previous_output(run_root)
    _osv_ending_in(monkeypatch, {WIRED[0]: lambda: TypeError("changed input")})
    _reading_what_is_loud(caplog)

    with pytest.raises(TypeError, match="changed input"):
        etl.main()

    assert s.loud(caplog, RUN_LOGGER) == [s.Said("ERROR", "OSV stack advisories ETL failed: TypeError: changed input", False)]
    assert _nothing_new_was_written(previous)


def test_the_line_that_closes_a_run_names_the_class_and_the_status_of_a_request_error_never_its_address(monkeypatch, run_root, caplog):
    """No request error reaches the line of ``main`` today (the handler of a service catches them, and a run that read nothing ends with its own error); the collection is replaced by one that raises, to pin what the line says."""

    def refusing():
        raise s.http_error(KEYED_OSV, status=503)

    monkeypatch.setattr(etl, "collect_stack_advisories", refusing)
    _reading_what_is_loud(caplog)

    with pytest.raises(requests.HTTPError):
        etl.main()

    assert s.loud(caplog, RUN_LOGGER) == [s.Said("ERROR", "OSV stack advisories ETL failed: HTTPError 503", False)]
    assert "example.invalid" not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text


class TestTabOsvSection:
    """The OSV companion card: absent, calm and hit states — KEV UI intact."""

    def _write_osv(self, tmp_path, monkeypatch, payload):
        data_dir = tmp_path / "data" / "security"
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "osv_stack_latest.json").write_text(json.dumps(payload), encoding="utf-8")
        monkeypatch.setattr(security_tab, "get_project_root", lambda: str(tmp_path))

    def test_absent_file_renders_no_osv_card(self, tmp_path, monkeypatch):
        monkeypatch.setattr(security_tab, "get_project_root", lambda: str(tmp_path))
        layout = str(security_tab.render_security_tab())
        assert "OSV" not in layout  # file absent → section stays quiet
        assert security_tab._load_osv_services() == []

    def test_calm_file_renders_quiet_success(self, tmp_path, monkeypatch):
        self._write_osv(tmp_path, monkeypatch, {"generated_at": "x", "services": [{"repo": "n8n-io/n8n", "service_label": "n8n", "advisories": []}], "total_advisories": 0})
        layout = str(security_tab.render_security_tab())
        assert "Avisos OSV (≥ alta): 0" in layout  # in Spanish since T-248
        assert "Avisos OSV (≥ alta) en tu stack" not in layout

    def test_broken_file_stays_quiet(self, tmp_path, monkeypatch):
        data_dir = tmp_path / "data" / "security"
        data_dir.mkdir(parents=True)
        (data_dir / "osv_stack_latest.json").write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(security_tab, "get_project_root", lambda: str(tmp_path))
        assert security_tab._load_osv_services() == []
        assert str(security_tab.render_security_tab())  # still renders

    def test_hits_render_with_link_badge_fixed_and_date(self, tmp_path, monkeypatch):
        services = [
            {
                "repo": "home-assistant/core",
                "service_label": "home-assistant",
                "advisories": [
                    {
                        "id": "GHSA-5hxg-r395-fqxx",
                        "summary": "RCE",
                        "severity": "CRITICAL",
                        "cvss_score": 9.3,
                        "severity_source": "cvss_v3",
                        "fixed_in": "2026.6.0",
                        "published": "2026-07-21",
                        "url": "https://osv.dev/vulnerability/GHSA-5hxg-r395-fqxx",
                    },
                    {
                        "id": "CVE-2026-23896",
                        "summary": "PrivEsc",
                        "severity": "HIGH",
                        "cvss_score": None,
                        "severity_source": "cvss_v4_approx",
                        "fixed_in": "",
                        "published": "2026-01-29",
                        "url": "https://osv.dev/vulnerability/CVE-2026-23896",
                    },
                ],
            }
        ]
        self._write_osv(tmp_path, monkeypatch, {"generated_at": "x", "services": services, "total_advisories": 2})
        layout = str(security_tab.render_security_tab())
        assert "Avisos OSV (≥ alta): 2" in layout
        assert "home-assistant" in layout
        assert "https://osv.dev/vulnerability/GHSA-5hxg-r395-fqxx" in layout
        # the severity badges speak Spanish since the integrator's follow-up of T-248
        assert "Badge(children='Crítica'" in layout and "Badge(children='Alta'" in layout
        assert "CVSS 9.3" in layout and "corregido en 2026.6.0" in layout
        assert "2026-07-21" in layout
        # No fixed-in → no badge; no score → no CVSS chip.
        assert "corregido en CVE-2026-23896" not in layout and "CVSS None" not in layout
        # The KEV UI sections stay intact alongside the new OSV section.
        assert "Vulnerabilidades explotadas" in layout and "Noticias de seguridad" in layout
        assert "0 CVEs explotados afectan a tu stack" in layout  # calm KEV card untouched
