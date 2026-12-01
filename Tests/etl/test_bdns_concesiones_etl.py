"""Tests for the state-wide grants ETL (BDNS, ``tipoAdministracion=C``) — T-142.

Fixture is a trimmed copy of a real BDNS answer (captured 2026-12-01). No network.
"""

import json
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

from src.config.settings import get_settings
from src.etl.spanish_public_aid import _portal_base
from src.etl.spanish_public_aid.bdns_concesiones_etl import ESPANA_MAX_PAGES, ESPANA_SOURCE_NAME, BdnsConcesionesETL, fetch_espana_grants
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
def etl() -> BdnsConcesionesETL:
    instance = BdnsConcesionesETL()
    instance.request_delay_seconds = 0
    return instance


def _full_page(item: dict) -> dict:
    return {"content": [dict(item, id=i, codConcesion=f"SB{i}") for i in range(_portal_base.BDNS_PAGE_SIZE)], "totalElements": 500}


class TestFetchEspanaGrants:
    def test_real_page_gives_one_grant_per_item(self, etl):
        with patch.object(etl, "get_json", return_value=_load("bdns_concessions_page.json")) as get_json:
            records = fetch_espana_grants(etl)
        assert len(records) == 3
        assert {r["kind"] for r in records} == {AidKind.GRANT.value}
        assert {r["territory"] for r in records} == {AidTerritory.ESPANA.value}
        assert {r["source_name"] for r in records} == {ESPANA_SOURCE_NAME}
        first = records[0]
        assert first["concession_date"] == date(2026, 11, 30)
        assert first["beneficiary"] == "AYUNTAMIENTO DE VILCHES"
        assert first["beneficiary_id"] == "P2309400F"
        assert first["amount"] == 7765.97
        assert first["bdns_id"] == "943796"
        assert first["url"].endswith("/convocatorias/943796")
        assert get_json.call_args.kwargs["params"]["tipoAdministracion"] == "C"
        assert get_json.call_args.kwargs["params"]["order"] == "fechaConcesion"

    def test_reads_the_next_page_only_while_the_last_one_was_full(self, etl):
        item = _load("bdns_concessions_page.json")["content"][0]
        pages = [_full_page(item)["content"], _full_page(item)["content"][:10]]
        with patch.object(_portal_base, "bdns_concessions_page", side_effect=pages) as page:
            records = fetch_espana_grants(etl)
        assert [call.kwargs["page"] for call in page.call_args_list] == [0, 1]
        assert len(records) == 60

    def test_short_first_page_stops_there(self, etl):
        item = _load("bdns_concessions_page.json")["content"][0]
        with patch.object(_portal_base, "bdns_concessions_page", return_value=[item, item]) as page:
            assert len(fetch_espana_grants(etl)) == 2
        assert page.call_count == 1
        assert ESPANA_MAX_PAGES == 2

    def test_run_writes_the_latest_file_in_the_temp_root(self, etl):
        with patch.object(etl, "get_json", return_value=_load("bdns_concessions_page.json")):
            metrics = etl.run()
        assert metrics.records_loaded == 3
        assert etl.latest_file == Path(get_settings().project_root) / "data" / "spanish_public_aid" / "output" / "bdns_concesiones_latest.json"
        payload = json.loads(etl.latest_file.read_text(encoding="utf-8"))
        assert payload["metadata"]["attribution"] == BDNS_ATTRIBUTION
