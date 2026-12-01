"""Tests for the Burjassot portal ETL (T-142): what BDNS publishes for the council's organ.

Fixtures are trimmed copies of real BDNS answers (captured 2026-12-01). No network.
"""

import json
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

from src.config.settings import get_settings
from src.etl.spanish_public_aid import _portal_base
from src.etl.spanish_public_aid.burjassot_ayudas_etl import BURJASSOT_ORGAN_CODE, BURJASSOT_SOURCE_NAME, BurjassotAyudasETL
from src.models.spanish_public_aid import AidKind, AidTerritory

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))


def _load(name: str):
    with open(FIXTURES_DIR / name, encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture()
def etl() -> BurjassotAyudasETL:
    instance = BurjassotAyudasETL()
    instance.request_delay_seconds = 0
    return instance


class TestExtract:
    def test_reads_organ_then_calls_then_grants(self, etl, monkeypatch):
        monkeypatch.setattr(_portal_base, "PORTAL_ATTEMPTS", 1)
        asked: list[tuple[str, dict | None]] = []

        def fake_get_json(url, params=None):
            asked.append((url, params))
            if url == _portal_base.BDNS_ORGAN_CODE_URL:
                return _load("bdns_organos_codigo_L01460787.json")
            if url == _portal_base.BDNS_CALLS_URL:
                return _load("bdns_organ_calls_page.json")
            if url == _portal_base.BDNS_CONCESSIONS_URL:
                return _load("bdns_organ_concessions_page.json")
            if url == _portal_base.BDNS_DETAIL_URL:
                return {}  # BDNS has no detail for this call: list values are kept as they are
            raise AssertionError(f"unexpected url {url}")

        with patch.object(etl, "get_json", side_effect=fake_get_json):
            records = etl.extract()
        assert asked[0] == (_portal_base.BDNS_ORGAN_CODE_URL, {"codigo": BURJASSOT_ORGAN_CODE})
        assert asked[1][1]["tipoAdministracion"] == "L" and asked[1][1]["organos"] == "2308"
        assert asked[2][0] == _portal_base.BDNS_DETAIL_URL
        assert asked[-1][0] == _portal_base.BDNS_CONCESSIONS_URL
        assert asked[-1][1]["order"] == "fechaConcesion" and asked[-1][1]["organos"] == "2308"
        calls = [r for r in records if r["kind"] == AidKind.CALL.value]
        grants = [r for r in records if r["kind"] == AidKind.GRANT.value]
        assert len(calls) == 3 and len(grants) == 3
        assert {r["territory"] for r in records} == {AidTerritory.BURJASSOT.value}
        assert {r["source_name"] for r in records} == {BURJASSOT_SOURCE_NAME}
        assert calls[0]["organizing_body"] == "AYUNTAMIENTO DE BURJASSOT"
        assert calls[0]["region"] == "BURJASSOT"
        assert all(c["url"].endswith(f"/convocatorias/{c['bdns_id']}") for c in calls)
        assert grants[0]["concession_date"] == date(2026, 10, 19)
        assert grants[0]["beneficiary_id"] == "B98707979"
        assert grants[0]["amount"] == 623.54

    def test_details_are_capped(self, etl, monkeypatch):
        monkeypatch.setattr("src.etl.spanish_public_aid.burjassot_ayudas_etl.BURJASSOT_MAX_DETAILS", 1)
        with (
            patch.object(etl, "get_json", side_effect=[_load("bdns_organos_codigo_L01460787.json"), _load("bdns_organ_calls_page.json")]),
            patch.object(_portal_base, "bdns_call_detail", return_value={}) as detail,
            patch.object(_portal_base, "bdns_concessions_page", return_value=[]),
        ):
            records = etl.extract()
        assert detail.call_count == 1
        assert len(records) == 3

    def test_unknown_organ_code_fails_the_run(self, etl):
        with patch.object(etl, "get_json", return_value={"tipoAdmon": "L", "ids": []}), pytest.raises(_portal_base.PortalUnavailableError):
            etl.extract()

    def test_run_writes_the_latest_file_in_the_temp_root(self, etl):
        with (
            patch.object(etl, "get_json", side_effect=[_load("bdns_organos_codigo_L01460787.json"), _load("bdns_organ_calls_page.json"), _load("bdns_organ_concessions_page.json")]),
            patch.object(_portal_base, "bdns_enrich_calls", lambda _etl, records, **_kw: records),
        ):
            metrics = etl.run()
        assert metrics.records_loaded == 6
        assert etl.latest_file == Path(get_settings().project_root) / "data" / "spanish_public_aid" / "output" / "spanish_public_aid_burjassot_latest.json"
        assert etl.circuit_breaker.state_file.parent.name == "burjassot"
