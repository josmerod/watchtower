"""Tests for the València portal ETL (T-142).

Fixtures are trimmed copies of the city's «Subvenciones y ayudas en tramitación» list and of real BDNS
answers for the city's VPD (captured 2026-12-01). No network.
"""

import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests

from src.config.settings import get_settings
from src.etl.spanish_public_aid import _portal_base
from src.etl.spanish_public_aid.valencia_ayudas_etl import VALENCIA_BDNS_SOURCE_NAME, VALENCIA_BDNS_VPD, VALENCIA_PORTAL_SOURCE_NAME, VALENCIA_PORTAL_URL, ValenciaAyudasETL, parse_valencia_portal_calls
from src.models.spanish_public_aid import AidKind, AidTerritory

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))


def _load(name: str):
    with open(FIXTURES_DIR / name, encoding="utf-8") as handle:
        return json.load(handle)


def _response(body: bytes) -> Mock:
    response = Mock(spec=requests.Response)
    response.status_code = 200
    response.content = body
    return response


@pytest.fixture()
def etl() -> ValenciaAyudasETL:
    instance = ValenciaAyudasETL()
    instance.request_delay_seconds = 0
    return instance


@pytest.fixture()
def portal_html() -> bytes:
    return (FIXTURES_DIR / "valencia_tramites_subvenciones.html").read_bytes()


class TestParsePortalCalls:
    def test_real_list_gives_one_call_per_link(self, portal_html):
        records = parse_valencia_portal_calls(portal_html.decode("utf-8"))
        assert len(records) == 8
        assert {r["kind"] for r in records} == {AidKind.CALL.value}
        assert {r["territory"] for r in records} == {AidTerritory.VALENCIA.value}
        assert {r["source_name"] for r in records} == {VALENCIA_PORTAL_SOURCE_NAME}
        first = records[0]
        assert first["title"] == "Subvenciones a la Innovación en la Ciudad de València 2026"
        assert first["url"] == "https://www.valencia.es/-/subvenciones-innovacion-valencia-2026"  # relative link resolved at the origin
        assert first["status"] == "En tramitación"
        assert first["open_for_applications"] is None  # the portal does not say: never inferred
        assert first["deadline_date"] is None and first["amount"] is None
        assert len({r["id"] for r in records}) == 8

    def test_page_without_the_list_gives_nothing(self):
        assert parse_valencia_portal_calls("<html><body><h2>Portal</h2></body></html>") == []


class TestExtract:
    def test_reads_the_portal_list_then_bdns_calls_and_grants(self, etl, portal_html, monkeypatch):
        monkeypatch.setattr("src.etl.spanish_public_aid.valencia_ayudas_etl.VALENCIA_MAX_DETAILS", 1)
        asked: list[tuple[str, dict | None]] = []

        def fake_get_json(url, params=None):
            asked.append((url, params))
            if url == _portal_base.BDNS_CALLS_URL:
                return _load("bdns_vpd_calls_page.json")
            if url == _portal_base.BDNS_DETAIL_URL:
                return _load("bdns_convocatoria_detail.json")
            if url == _portal_base.BDNS_CONCESSIONS_URL:
                return _load("bdns_organ_concessions_page.json")
            raise AssertionError(f"unexpected url {url}")

        with patch.object(etl, "get", return_value=_response(portal_html)) as get, patch.object(etl, "get_json", side_effect=fake_get_json):
            records = etl.extract()
        assert get.call_count == 1 and get.call_args.args[0] == VALENCIA_PORTAL_URL
        assert asked[0][1]["vpd"] == VALENCIA_BDNS_VPD and asked[0][1]["pageSize"] == 50
        assert asked[-1][1]["vpd"] == VALENCIA_BDNS_VPD and asked[-1][1]["order"] == "fechaConcesion"
        portal_calls = [r for r in records if r["source_name"] == VALENCIA_PORTAL_SOURCE_NAME]
        bdns_records = [r for r in records if r["source_name"] == VALENCIA_BDNS_SOURCE_NAME]
        assert len(portal_calls) == 8
        assert len([r for r in bdns_records if r["kind"] == AidKind.CALL.value]) == 5
        assert len([r for r in bdns_records if r["kind"] == AidKind.GRANT.value]) == 3
        assert {r["territory"] for r in records} == {AidTerritory.VALENCIA.value}

    def test_run_writes_the_latest_file_in_the_temp_root(self, etl, portal_html):
        with (
            patch.object(etl, "get", return_value=_response(portal_html)),
            patch.object(etl, "get_json", side_effect=[_load("bdns_vpd_calls_page.json"), _load("bdns_organ_concessions_page.json")]),
            patch.object(_portal_base, "bdns_enrich_calls", lambda _etl, records, **_kw: records),
        ):
            metrics = etl.run()
        assert metrics.records_loaded == 16
        assert etl.latest_file == Path(get_settings().project_root) / "data" / "spanish_public_aid" / "output" / "spanish_public_aid_valencia_latest.json"
        assert etl.latest_file.exists()
