"""Tests for the España calls ETL: the state administration's newest calls from BDNS (``tipoAdministracion=C``).

Fixtures under ``Tests/etl/fixtures/bdns_state_*.json`` are trimmed copies of real SNPSAP API answers
(captured 2026-12-01). No network: the ETL's own ``get_json`` is patched.
"""

import json
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from src.config.settings import get_settings
from src.etl.spanish_public_aid import _portal_base
from src.etl.spanish_public_aid._portal_base import PortalRefusedError, parse_bdns_date, run_portal
from src.etl.spanish_public_aid.bdns_convocatorias_etl import ESPANA_MAX_DETAILS, ESPANA_MAX_PAGES, ESPANA_SOURCE_NAME, BdnsConvocatoriasETL, fetch_espana_calls
from src.models.spanish_public_aid import BDNS_ATTRIBUTION, AidKind, AidTerritory

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))


def _load(name: str):
    with open(FIXTURES_DIR / name, encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture()
def page() -> dict:
    return _load("bdns_state_calls_page.json")


@pytest.fixture()
def detail() -> dict:
    return _load("bdns_state_convocatoria_detail.json")


@pytest.fixture()
def etl() -> BdnsConvocatoriasETL:
    instance = BdnsConvocatoriasETL()
    instance.request_delay_seconds = 0
    return instance


def _answer(url: str, *, page: dict, detail: dict | None, params: dict | None = None) -> dict | None:
    """The JSON BDNS answers for one request: the calls page, the detail of the first call, nothing else."""
    if "busqueda" in url:
        return page
    return detail if (params or {}).get("numConv") == page["content"][0]["numeroConvocatoria"] else None  # 204 No Content


class TestParseBdnsDate:
    """Date parsing must handle ISO payloads and dd/MM/yyyy query-format strings."""

    def test_iso_format(self):
        assert parse_bdns_date("2026-08-27") == date(2026, 8, 27)

    def test_spanish_format(self):
        assert parse_bdns_date("27/08/2026") == date(2026, 8, 27)

    def test_spanish_short_year(self):
        assert parse_bdns_date("27/08/26") == date(2026, 8, 27)

    def test_missing_values(self):
        assert parse_bdns_date(None) is None
        assert parse_bdns_date("") is None
        assert parse_bdns_date("   ") is None

    def test_garbage_is_tolerated(self):
        assert parse_bdns_date("not-a-date") is None
        assert parse_bdns_date("31/31/2026") is None

    def test_datetime_objects(self):
        assert parse_bdns_date(datetime(2026, 8, 27, 12, 0)) == date(2026, 8, 27)
        assert parse_bdns_date(date(2026, 8, 27)) == date(2026, 8, 27)


class TestFetchEspanaCalls:
    def test_real_page_gives_one_call_per_item(self, etl, page, detail):
        with patch.object(etl, "get_json", side_effect=lambda url, **params: _answer(url, page=page, detail=detail, **params)):
            records = fetch_espana_calls(etl)

        assert len(records) == len(page["content"])
        assert {r["kind"] for r in records} == {AidKind.CALL.value}
        assert {r["territory"] for r in records} == {AidTerritory.ESPANA.value}
        assert {r["source_name"] for r in records} == {ESPANA_SOURCE_NAME}

    def test_the_first_call_carries_what_its_detail_publishes(self, etl, page, detail):
        with patch.object(etl, "get_json", side_effect=lambda url, **params: _answer(url, page=page, detail=detail, **params)):
            first = fetch_espana_calls(etl)[0]

        assert first["bdns_id"] == "945631"
        assert first["url"] == "https://www.pap.hacienda.gob.es/bdnstrans/GE/es/bdnstrans/convocatorias/945631"
        assert first["title"].startswith("Resolución la presidenta del Instituto de las Mujeres")
        assert first["organizing_body"] == "INSTITUTO DE LAS MUJERES"
        assert first["region"] == "ES - ESPAÑA"
        assert first["registered_date"] == date(2026, 11, 30)
        assert first["opening_date"] == date(2026, 7, 13)
        assert first["deadline_date"] == date(2026, 7, 24)
        assert first["amount"] == 200000
        assert first["summary"] == "Investigación, desarrollo e innovación"
        # An ordinary call whose deadline is past: BDNS's "abierto" is False and the dates agree.
        assert first["open_ended"] is False
        assert first["open_for_applications"] is False
        assert first["status"] == "Cerrada"

    def test_a_call_without_detail_keeps_what_the_list_publishes(self, etl, page, detail):
        with patch.object(etl, "get_json", side_effect=lambda url, **params: _answer(url, page=page, detail=detail, **params)):
            second = fetch_espana_calls(etl)[1]

        assert second["bdns_id"] == "945615"
        assert second["registered_date"] == date(2026, 11, 30)
        assert second["organizing_body"] == "SUBSECRETARÍA DE VIVIENDA Y AGENDA URBANA"
        assert second["deadline_date"] is None
        assert second["amount"] is None
        assert second["open_for_applications"] is None  # never guessed
        assert second["status"] is None

    def test_asks_bdns_for_the_state_administration_newest_first(self, etl, page, detail):
        with patch.object(etl, "get_json", side_effect=lambda url, **params: _answer(url, page=page, detail=detail, **params)) as get_json:
            fetch_espana_calls(etl)

        calls = [call for call in get_json.call_args_list if "busqueda" in call.args[0]]
        assert len(calls) == 1  # a short page is the last one
        assert calls[0].kwargs["params"] == {"page": 0, "pageSize": 50, "order": "fechaRecepcion", "direccion": "desc", "tipoAdministracion": "C"}  # codespell:ignore direccion
        details = [call for call in get_json.call_args_list if "busqueda" not in call.args[0]]
        assert [call.kwargs["params"] for call in details] == [{"numConv": item["numeroConvocatoria"], "vpd": "GE"} for item in page["content"]]  # newest first

    def test_details_are_capped_to_the_newest_calls(self, etl, page, detail):
        with (
            patch("src.etl.spanish_public_aid.bdns_convocatorias_etl.ESPANA_MAX_DETAILS", 2),
            patch.object(etl, "get_json", side_effect=lambda url, **params: _answer(url, page=page, detail=None, **params)) as get_json,
        ):
            records = fetch_espana_calls(etl)

        assert [call.kwargs["params"]["numConv"] for call in get_json.call_args_list if "busqueda" not in call.args[0]] == ["945631", "945615"]
        assert all(record["deadline_date"] is None for record in records)  # "No Content" is not an error

    def test_reads_the_next_page_only_while_the_last_one_was_full(self, etl, page):
        item = page["content"][0]
        with patch.object(_portal_base, "bdns_calls_page", side_effect=[[item] * 50, [item, item]]) as calls, patch.object(_portal_base, "bdns_call_detail", return_value={}) as detail:
            records = fetch_espana_calls(etl)

        assert [call.kwargs["page"] for call in calls.call_args_list] == [0, 1]
        assert calls.call_args_list[0].kwargs["tipo_administracion"] == "C"
        assert len(records) == 52
        assert detail.call_count == ESPANA_MAX_DETAILS == 25
        assert ESPANA_MAX_PAGES == 2

    def test_a_short_first_page_stops_there(self, etl, page):
        item = page["content"][0]
        with patch.object(_portal_base, "bdns_calls_page", return_value=[item]) as calls, patch.object(_portal_base, "bdns_call_detail", return_value={}):
            assert len(fetch_espana_calls(etl)) == 1
        assert calls.call_count == 1

    def test_items_without_title_or_number_are_dropped(self, etl):
        items = [{"numeroConvocatoria": "1", "descripcion": "Call"}, {"numeroConvocatoria": "", "descripcion": "No number"}, {"numeroConvocatoria": "3"}]
        with patch.object(_portal_base, "bdns_calls_page", return_value=items), patch.object(_portal_base, "bdns_call_detail", return_value={}):
            records = fetch_espana_calls(etl)
        assert [record["bdns_id"] for record in records] == ["1"]


class TestRun:
    def test_run_writes_the_latest_file_in_the_temp_root(self, etl, page, detail):
        with patch.object(etl, "get_json", side_effect=lambda url, **params: _answer(url, page=page, detail=detail, **params)):
            metrics = etl.run()

        assert metrics.records_loaded == len(page["content"])
        assert etl.latest_file == Path(get_settings().project_root) / "data" / "spanish_public_aid" / "output" / "bdns_convocatorias_latest.json"
        payload = json.loads(etl.latest_file.read_text(encoding="utf-8"))
        assert payload["metadata"]["attribution"] == BDNS_ATTRIBUTION
        assert payload["metadata"]["territory"] == "espana"
        assert payload["metadata"]["counts"] == {"convocatoria": len(page["content"]), "concesion": 0}
        first = next(item for item in payload["items"] if item["bdns_id"] == "945631")
        assert first["deadline_date"] == "2026-07-24"
        assert first["amount"] == 200000.0
        assert first["published_date"] == "2026-11-30"  # what the freshness watcher ages
        assert sorted(p.name for p in etl.latest_file.parent.glob("bdns_convocatorias_2*.json"))  # the stamped copy

    def test_a_refusal_fails_the_run_and_writes_nothing(self, etl):
        with patch.object(etl, "get_json", side_effect=PortalRefusedError("HTTP 403")) as get_json:
            assert run_portal(etl) == 1
        assert get_json.call_count == 1  # a 4xx is never retried
        assert not etl.latest_file.exists()

    def test_an_empty_answer_keeps_the_previous_file(self, etl, page):
        with patch.object(etl, "get_json", side_effect=lambda url, **params: _answer(url, page=page, detail=None, **params)):
            etl.run()
        before = etl.latest_file.read_text(encoding="utf-8")
        empty = {"content": [], "last": True}
        with patch.object(etl, "get_json", return_value=empty) as get_json:
            assert run_portal(etl) == 0
        assert get_json.call_count == 1
        assert etl.latest_file.read_text(encoding="utf-8") == before
