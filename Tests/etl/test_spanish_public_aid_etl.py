"""Tests for the LABORA ETL — the reduced ``spanish_public_aid_etl.py`` (T-142).

The fixture is a trimmed copy of LABORA's 2026 «Ayudas fomento del empleo» page (captured 2026-12-01):
three entries, two «ABIERTO» and one «CERRADO». No network, no real ``data/``.
"""

from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests

from src.config.settings import get_settings
from src.etl.spanish_public_aid.spanish_public_aid_etl import LABORA_SOURCE_NAME, LABORA_YEAR_URL, LaboraAidsETL, labora_year_urls, parse_labora_page
from src.models.spanish_public_aid import AidKind, AidTerritory

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))


def _response(body: bytes) -> Mock:
    response = Mock(spec=requests.Response)
    response.status_code = 200
    response.content = body
    return response


@pytest.fixture()
def etl() -> LaboraAidsETL:
    instance = LaboraAidsETL()
    instance.request_delay_seconds = 0
    return instance


@pytest.fixture()
def page_html() -> bytes:
    return (FIXTURES_DIR / "labora_fomento_2026.html").read_bytes()


class TestLaboraAidsETL:
    def test_only_labora_is_left(self, etl):
        assert not hasattr(etl, "sources")  # the six-source loop is gone with the five portals read elsewhere
        assert etl.portal == "labora"
        assert etl.file_stem == "spanish_public_aid_labora"
        assert etl.territory is AidTerritory.COMUNITAT_VALENCIANA

    def test_year_urls_cover_last_current_and_next_year(self):
        # Last year's page is where the former multi-source ETL read from: nothing it listed disappears.
        assert labora_year_urls(date(2026, 12, 1)) == [LABORA_YEAR_URL.format(year=year) for year in (2025, 2026, 2027)]

    def test_real_page_gives_one_call_per_entry(self, page_html):
        records = parse_labora_page(page_html.decode("utf-8"))
        assert len(records) == 3
        assert {r["kind"] for r in records} == {AidKind.CALL.value}
        assert {r["source_name"] for r in records} == {LABORA_SOURCE_NAME}
        open_flags = [r["open_for_applications"] for r in records]
        assert open_flags.count(True) == 2 and open_flags.count(False) == 1
        first = records[0]
        assert first["title"].startswith('Ayudas a personas trabajadoras autónomas afectadas por la DANA "ADAM"')
        assert first["status"].startswith("Plazo de solicitud ABIERTO")
        assert (
            first["url"]
            == "https://labora.gva.es/es/empreses/busque-ajudes-subvencions/ajudes-foment-de-l-ocupacio-2026/-/asset_publisher/Z9N0xsSGbr3w/content/ajudes-a-persones-treballadores-aut%C3%B2nomes-afectades-per-la-dana-adam-dels-d%C3%ADes-18-i-19-d-octubre-de-2026"
        )
        assert "?" not in first["url"]  # Liferay portlet parameters stripped
        assert first["organizing_body"].startswith("LABORA")
        closed = next(r for r in records if r["open_for_applications"] is False)
        assert closed["status"] == "Plazo CERRADO"
        assert len({r["id"] for r in records}) == 3

    def test_entries_without_a_link_or_title_are_skipped(self):
        html = '<div class="asset-abstract"><h3 class="asset-title"></h3></div><div class="asset-abstract"><h3 class="asset-title"><a href="/x">T</a></h3></div>'
        records = parse_labora_page(html)
        assert [r["title"] for r in records] == ["T"]
        assert records[0]["open_for_applications"] is None and records[0]["status"] is None

    def test_extract_reads_three_year_pages(self, etl, page_html):
        with patch.object(etl, "get", return_value=_response(page_html)) as get, patch("src.etl.spanish_public_aid.spanish_public_aid_etl.date") as fake_date:
            fake_date.today.return_value = date(2026, 12, 1)
            records = etl.extract()
        assert [call.args[0] for call in get.call_args_list] == [LABORA_YEAR_URL.format(year=year) for year in (2025, 2026, 2027)]
        assert len(records) == 9

    def test_run_writes_the_latest_file_in_the_temp_root(self, etl, page_html):
        with patch.object(etl, "get", return_value=_response(page_html)):
            metrics = etl.run()
        assert metrics.records_loaded == 3  # same page three times: duplicates by id collapse
        assert etl.latest_file == Path(get_settings().project_root) / "data" / "spanish_public_aid" / "output" / "spanish_public_aid_labora_latest.json"
        assert etl.latest_file.exists()
