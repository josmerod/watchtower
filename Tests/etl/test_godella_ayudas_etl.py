"""Tests for the Godella portal ETL (T-142).

Fixtures are trimmed copies of the two API lists the portal page loads (captured 2026-12-01). No network.
"""

import json
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

from src.config.settings import get_settings
from src.etl.spanish_public_aid import _portal_base
from src.etl.spanish_public_aid import godella_ayudas_etl as module
from src.etl.spanish_public_aid.godella_ayudas_etl import GODELLA_API_BASE, GODELLA_ENTIDAD, GodellaAyudasETL, clean_portal_url, parse_godella_calls, parse_godella_date, parse_godella_grants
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
def etl() -> GodellaAyudasETL:
    instance = GodellaAyudasETL()
    instance.request_delay_seconds = 0
    return instance


class TestParsers:
    def test_clean_portal_url(self):
        assert clean_portal_url("https://sede.godella.es/tablondeanuncios/anuncio.aspx?id=1") == "https://sede.godella.es/tablondeanuncios/anuncio.aspx?id=1"
        assert clean_portal_url("http:/www.godella.es/va/holidays/page/nadal") == "http://www.godella.es/va/holidays/page/nadal"
        assert clean_portal_url("None") is None
        assert clean_portal_url("") is None
        assert clean_portal_url(None) is None
        assert clean_portal_url("www.godella.es/x") is None

    def test_parse_godella_date_mixes_formats(self):
        assert parse_godella_date("2026-10-01") == date(2026, 10, 1)
        assert parse_godella_date("2026-10-01T00:00:00") == date(2026, 10, 1)
        assert parse_godella_date("01/10/2026") == date(2026, 10, 1)
        assert parse_godella_date("01/10/2026 00:00:00") == date(2026, 10, 1)
        assert parse_godella_date("") is None
        assert parse_godella_date("abc") is None

    def test_calls_from_the_real_list(self):
        calls = parse_godella_calls(_load("godella_convocatorias.json"))
        assert len(calls) == 8
        assert {c["kind"] for c in calls} == {AidKind.CALL.value}
        assert {c["territory"] for c in calls} == {AidTerritory.GODELLA.value}
        assert all(c["url"] == "https://www.godella.es/es/transparencia/subvenciones" for c in calls)
        assert all(c["bdns_id"] is None for c in calls)  # the portal's own ids are not BDNS numbers
        assert all(c["organizing_body"] == "AYUNTAMIENTO DE GODELLA" for c in calls)
        dates = [c["registered_date"] for c in calls]
        assert dates == sorted(dates, reverse=True)  # newest first
        assert calls[0]["registered_date"] == date(2026, 11, 25)
        assert calls[0]["deadline_date"] is None and calls[0]["amount"] is None  # the portal publishes neither

    def test_call_without_title_falls_back_to_valencian_title(self):
        records = parse_godella_calls([{"id1": "1", "Convocatoria": "", "ConvocatoriaLang": "AJUDES 2026", "date": "2026-01-01"}])
        assert records[0]["title"] == "AJUDES 2026"

    def test_grants_from_the_real_list(self):
        grants = parse_godella_grants(_load("godella_concesiones.json"))
        assert len(grants) == 8
        assert {g["kind"] for g in grants} == {AidKind.GRANT.value}
        newest = grants[0]
        assert newest["concession_date"] == date(2026, 11, 13)
        assert newest["beneficiary_id"] and newest["beneficiary"]
        assert " " not in newest["beneficiary_id"]
        assert newest["amount"] is not None and newest["amount"] > 0
        assert newest["region"] == "Godella"
        assert all(g["id"].startswith("godella-concesion:") for g in grants)

    def test_grants_limit_keeps_the_newest(self):
        grants = parse_godella_grants(_load("godella_concesiones.json"), limit=3)
        assert len(grants) == 3
        assert [g["concession_date"] for g in grants] == sorted((g["concession_date"] for g in grants), reverse=True)

    def test_grant_without_beneficiary_is_dropped(self):
        assert parse_godella_grants([{"id1": "1", "Importe": "300"}]) == []

    def test_non_list_payloads_give_nothing(self):
        assert parse_godella_calls({"data": "oops"}) == []
        assert parse_godella_grants(None) == []


class TestExtract:
    def test_exactly_two_requests(self, etl):
        calls_payload = _load("godella_convocatorias.json")
        grants_payload = _load("godella_concesiones.json")
        asked: list[str] = []

        def fake_get_json(url, params=None):
            asked.append(url)
            if url == f"{GODELLA_API_BASE}/convocatorias/{GODELLA_ENTIDAD}":
                return calls_payload
            if url == f"{GODELLA_API_BASE}/concesiones/{GODELLA_ENTIDAD}":
                return grants_payload
            raise AssertionError(f"unexpected url {url}")

        with patch.object(etl, "get_json", side_effect=fake_get_json):
            records = etl.extract()
        assert len(asked) == 2
        assert len([r for r in records if r["kind"] == AidKind.CALL.value]) == 8
        assert len([r for r in records if r["kind"] == AidKind.GRANT.value]) == 8

    def test_run_writes_the_latest_file_in_the_temp_root(self, etl):
        with patch.object(etl, "get_json", side_effect=[_load("godella_convocatorias.json"), _load("godella_concesiones.json")]):
            metrics = etl.run()
        assert metrics.records_loaded == 16
        assert etl.latest_file == Path(get_settings().project_root) / "data" / "spanish_public_aid" / "output" / "spanish_public_aid_godella_latest.json"
        assert etl.latest_file.exists()
