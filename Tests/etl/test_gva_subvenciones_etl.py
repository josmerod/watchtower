"""Tests for the GVA Oberta grants ETL (T-216).

Every test runs on pages saved from the real portal on 2026-12-01 under ``Tests/etl/fixtures/``
(trimmed copies): the CSV export of an 8-day window and the HTML results page. No network.
"""

from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests

from src.config.settings import get_settings
from src.etl.spanish_public_aid import gva_subvenciones_etl as gva_module
from src.etl.spanish_public_aid._portal_base import PortalRefusedError, PortalUnavailableError
from src.etl.spanish_public_aid.gva_subvenciones_etl import (
    GVA_LOOKBACK_DAYS,
    GVA_SEARCH_URL,
    GvaSubvencionesETL,
    gva_export_url,
    gva_search_url,
    parse_gva_date,
    parse_gva_export,
    parse_gva_search_html,
)
from src.models.spanish_public_aid import AidKind, AidTerritory, PortalAidModel

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))


@pytest.fixture()
def export_csv() -> str:
    return (FIXTURES_DIR / "gva_oberta_concessions.csv").read_bytes().decode("utf-8-sig")


@pytest.fixture()
def search_html() -> str:
    return (FIXTURES_DIR / "gva_oberta_search.html").read_text(encoding="utf-8")


@pytest.fixture()
def etl() -> GvaSubvencionesETL:
    instance = GvaSubvencionesETL()
    instance.request_delay_seconds = 0
    return instance


def _response(body: bytes, status: int = 200) -> Mock:
    response = Mock(spec=requests.Response)
    response.status_code = status
    response.content = body
    return response


class TestUrls:
    def test_export_url_carries_the_window_as_portlet_params(self):
        url = gva_export_url(date(2026, 10, 1), date(2026, 10, 9))
        assert url.startswith(GVA_SEARCH_URL + "?")
        assert "_subvenciones_WAR_subvencionesportlet_accion=csv" in url
        assert "%22fechaInicio%22%3A%222026-10-01%22" in url
        assert "%22fechaFinal%22%3A%222026-10-09%22" in url

    def test_search_url_keeps_only_given_filters(self):
        assert gva_search_url() == GVA_SEARCH_URL
        assert gva_search_url(bdns="936031", nif="", verDetalle="2107457") == f"{GVA_SEARCH_URL}?bdns=936031&verDetalle=2107457"


class TestParseGvaDate:
    def test_iso_and_spanish_formats(self):
        assert parse_gva_date("2026-10-09") == date(2026, 10, 9)
        assert parse_gva_date("09/10/2026") == date(2026, 10, 9)

    def test_missing_or_garbage(self):
        assert parse_gva_date(None) is None
        assert parse_gva_date("") is None
        assert parse_gva_date("N/A") is None
        assert parse_gva_date("pronto") is None


class TestParseGvaExport:
    def test_real_export_gives_one_grant_per_row(self, export_csv):
        records = parse_gva_export(export_csv)
        assert len(records) == 25
        assert {r["kind"] for r in records} == {AidKind.GRANT.value}
        assert {r["territory"] for r in records} == {AidTerritory.COMUNITAT_VALENCIANA.value}
        assert len({r["id"] for r in records}) == 25

    def test_first_row_fields(self, export_csv):
        first = parse_gva_export(export_csv)[0]
        assert first["concession_date"] == date(2026, 10, 9)
        assert first["beneficiary"] == "Consolat de la Llotja de València"
        assert first["beneficiary_id"] == "Q4676008H"
        assert first["amount"] == 20000.0
        assert first["amount_paid"] == 0.0
        assert first["bdns_id"] == "936031"
        assert first["organizing_body"] == "Secretaría Autonómica de Agricultura, Agua, Ganadería y Pesca — A10052520"
        assert first["region"] == "València, Valencia/València"
        assert first["status"] == "Directa"
        assert first["summary"] == "Agricultura, Pesca y Alimentación"
        assert first["title"].startswith("RESOLUCIÓN DEL CONSELLER DE AGRICULTURA")
        assert first["url"] == f"{GVA_SEARCH_URL}?bdns=936031&nif=Q4676008H"
        assert first["source_name"] == "GVA Oberta · Subvenciones concedidas"

    def test_every_record_validates_as_the_model(self, export_csv):
        models = [PortalAidModel.model_validate(r) for r in parse_gva_export(export_csv)]
        assert sum(m.amount or 0 for m in models) > 0

    def test_empty_or_html_body_gives_nothing(self):
        assert parse_gva_export("") == []
        assert parse_gva_export("<html><body>maintenance</body></html>") == []


class TestParseGvaSearchHtml:
    def test_real_results_page_gives_one_grant_per_card(self, search_html):
        records = parse_gva_search_html(search_html)
        assert len(records) == 3
        first = records[0]
        assert first["kind"] == AidKind.GRANT.value
        assert first["title"].startswith("Convenio entre Generalitat")
        assert first["concession_date"] == date(2026, 10, 30)
        assert first["beneficiary"] == "FEDERACIÓN AUTONÓMICA DE ASOCIACIONES GITANAS DE LA COMUNIDAD VALENCIANA"
        assert first["amount"] == 250000.0
        assert first["organizing_body"] == "Secretaria Autonómica de Vivienda"
        assert first["url"] == f"{GVA_SEARCH_URL}?verDetalle=2107457"
        assert first["bdns_id"] is None
        assert {r["id"] for r in records}.__len__() == 3

    def test_page_without_results_gives_nothing(self):
        assert parse_gva_search_html("<html><body>No hay resultados.</body></html>") == []


class TestExtract:
    def test_reads_the_csv_export_first(self, etl, export_csv):
        with patch.object(etl, "get", return_value=_response(export_csv.encode("utf-8"))) as get:
            records = etl.extract()
        assert len(records) == 25
        assert get.call_count == 1
        assert "_accion=csv" in get.call_args.args[0]
        assert get.call_args.kwargs["accept"].startswith("text/csv")

    def test_falls_back_to_the_results_page_when_the_export_is_unavailable(self, etl, search_html):
        with patch.object(etl, "get", side_effect=[PortalUnavailableError("HTTP 500"), _response(search_html.encode("utf-8"))]) as get:
            records = etl.extract()
        assert len(records) == 3
        assert get.call_count == 2
        assert "fechaInicio=" in get.call_args.args[0]
        assert "fechaFinal=" in get.call_args.args[0]

    def test_falls_back_when_the_export_has_no_rows(self, etl, search_html):
        with patch.object(etl, "get", side_effect=[_response(b""), _response(search_html.encode("utf-8"))]):
            assert len(etl.extract()) == 3

    def test_refusal_is_raised_not_retried(self, etl):
        etl.session = Mock()
        etl.session.get.return_value = _response(b"", status=403)
        with pytest.raises(PortalRefusedError):
            etl.extract()
        assert etl.session.get.call_count == 1

    def test_window_is_the_last_lookback_days(self, etl, export_csv):
        """The window ends today and starts 45 days back. Today is frozen at the day the fixture page was saved, so the
        assertion does not rot with the calendar (it failed by itself on 2026-12-02)."""
        with patch.object(gva_module, "date", wraps=date) as clock, patch.object(etl, "get", return_value=_response(export_csv.encode("utf-8"))) as get:
            clock.today.return_value = date(2026, 12, 1)
            etl.extract()
        url = get.call_args.args[0]
        assert "%22fechaFinal%22%3A%222026-12-01%22" in url
        assert "%22fechaInicio%22%3A%222026-10-17%22" in url
        assert GVA_LOOKBACK_DAYS == 45


class TestRun:
    def test_run_writes_the_latest_file_in_the_temp_root(self, etl, export_csv):
        with patch.object(etl, "get", return_value=_response(export_csv.encode("utf-8"))):
            metrics = etl.run()
        assert metrics.records_loaded == 25
        latest = Path(get_settings().project_root) / "data" / "spanish_public_aid" / "output" / "spanish_public_aid_comunidad_valenciana_latest.json"
        assert etl.latest_file == latest and latest.exists()
        assert etl.circuit_breaker.state_file.parent.name == "gva-oberta"
