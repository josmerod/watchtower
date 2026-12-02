"""Tests for the GVA calls ETL: the Generalitat's newest calls from BDNS (``tipoAdministracion=A``, filtered by the region's organs).

Fixtures under ``Tests/etl/fixtures/bdns_gva_*.json`` are trimmed copies of real SNPSAP API answers (captured 2026-12-01).
No network: the ETL's own ``get_json`` is patched. The last class reads the written file the way the Ayudas tab and the
API do, so that a record of this portal is known to reach both.
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import src.api.public as public_api
from src.api.main import app
from src.config.settings import get_settings
from src.etl.spanish_public_aid import _portal_base
from src.etl.spanish_public_aid._portal_base import PortalRefusedError, PortalUnavailableError, run_portal
from src.etl.spanish_public_aid.gva_convocatorias_etl import GVA_MAX_DETAILS, GVA_MAX_PAGES, GVA_SOURCE_NAME, GvaConvocatoriasETL, fetch_gva_calls, gva_organ_ids, main
from src.models.spanish_public_aid import BDNS_ATTRIBUTION, BDNS_LEGAL_NOTICE_URL, AidKind, AidTerritory
from src.web.dashboard.components import spanish_public_aid_tab as tab

FIXTURES_DIR = Path(__file__).parent / "fixtures"
ORGANS_URL = "https://www.pap.hacienda.gob.es/bdnstrans/api/organos"
REGION_ORGANS = [9, 2086, 7212, 2568, 506, 4559, 4363, 530, 4546, 2307, 4341]  # the region's node, then its organs, as the fixture tree lists them
LATEST_FILE = Path("data") / "spanish_public_aid" / "output" / "spanish_public_aid_gva_convocatorias_latest.json"


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))


def _load(name: str):
    with open(FIXTURES_DIR / name, encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture()
def tree() -> list:
    return _load("bdns_gva_organos_tree.json")


@pytest.fixture()
def page() -> dict:
    return _load("bdns_gva_calls_page.json")


@pytest.fixture()
def detail() -> dict:
    return _load("bdns_gva_convocatoria_detail.json")


@pytest.fixture()
def etl() -> GvaConvocatoriasETL:
    instance = GvaConvocatoriasETL()
    instance.request_delay_seconds = 0
    return instance


def _answer(url: str, *, tree: list, page: dict, detail: dict | None, params: dict | None = None) -> object:
    """The JSON BDNS answers for one request: the organ tree, a calls page, the detail of the first call, nothing else."""
    if url.endswith("/organos"):
        return tree
    if "busqueda" in url:
        return page
    return detail if (params or {}).get("numConv") == page["content"][0]["numeroConvocatoria"] else None  # 204 No Content


def _bdns(etl: GvaConvocatoriasETL, tree: list, page: dict, detail: dict | None = None):
    """A patch of the ETL's ``get_json`` that answers like BDNS would for the three fixtures."""
    return patch.object(etl, "get_json", side_effect=lambda url, **params: _answer(url, tree=tree, page=page, detail=detail, **params))


def _on(day: str):
    """Freeze the day the records are judged on: BDNS dates are fixed, the calendar is not."""
    fixed = date.fromisoformat(day)
    real_record = _portal_base.bdns_call_record
    return patch.object(_portal_base, "bdns_call_record", side_effect=lambda item, **fields: real_record(item, **(fields | {"today": fixed})))


def _requests(get_json) -> list[tuple[str, dict]]:
    return [(call.args[0], call.kwargs.get("params") or {}) for call in get_json.call_args_list]


def _detail_lookups(get_json) -> list[str]:
    return [params["numConv"] for url, params in _requests(get_json) if "busqueda" not in url and not url.endswith("/organos")]


def _texts(node) -> list[str]:
    """Every string a component tree shows, in document order."""
    if hasattr(node, "to_plotly_json"):
        return _texts(node.to_plotly_json()["props"])
    if isinstance(node, dict):
        return [text for key in ("props", "children", "options", "label") for text in _texts(node.get(key))]
    if isinstance(node, (list, tuple)):
        return [text for item in node for text in _texts(item)]
    return [node] if isinstance(node, str) else []


class TestOrganIds:
    """The search filters organs by internal id; the region's ids come from the organ tree, every run."""

    def test_the_region_node_and_every_organ_under_it(self, etl, tree):
        with patch.object(etl, "get_json", return_value=tree) as get_json:
            assert gva_organ_ids(etl) == REGION_ORGANS

        assert _requests(get_json) == [(ORGANS_URL, {"vpd": "GE", "idAdmon": "A"})]

    def test_the_region_is_matched_without_accents_case_or_double_spaces(self, etl):
        renamed = [{"descripcion": "Comunidad  Valenciana ", "id": 9, "children": [{"id": 7, "descripcion": "Conselleria"}]}]
        with patch.object(etl, "get_json", return_value=renamed):
            assert gva_organ_ids(etl) == [9, 7]

    def test_organs_nested_deeper_are_collected_too(self, etl):
        nested = [{"descripcion": "COMUNITAT VALENCIANA", "id": 9, "children": [{"id": 7, "descripcion": "Conselleria", "children": [{"id": 8, "descripcion": "Dirección"}]}, {"id": "x"}, "texto"]}]
        with patch.object(etl, "get_json", return_value=nested):
            assert gva_organ_ids(etl) == [9, 7, 8]

    def test_a_tree_without_the_region_is_unavailable(self, etl, tree):
        without_region = [node for node in tree if node["id"] != 9]
        with patch.object(etl, "get_json", return_value=without_region), pytest.raises(PortalUnavailableError, match="COMUNITAT VALENCIANA"):
            gva_organ_ids(etl)

    def test_an_answer_that_is_not_a_tree_is_unavailable(self, etl):
        for answer in (None, {"content": []}, "[]"):
            with patch.object(etl, "get_json", return_value=answer), pytest.raises(PortalUnavailableError):
                gva_organ_ids(etl)


class TestFetchGvaCalls:
    def test_the_real_page_gives_one_call_per_item(self, etl, tree, page, detail):
        with _bdns(etl, tree, page, detail):
            records = fetch_gva_calls(etl)

        assert len(records) == len(page["content"])
        assert {record["kind"] for record in records} == {AidKind.CALL.value}
        assert {record["territory"] for record in records} == {AidTerritory.COMUNITAT_VALENCIANA.value}
        assert {record["source_name"] for record in records} == {GVA_SOURCE_NAME}

    def test_the_first_call_carries_what_its_detail_publishes(self, etl, tree, page, detail):
        with _bdns(etl, tree, page, detail), _on("2026-12-01"):
            first = fetch_gva_calls(etl)[0]

        assert first["bdns_id"] == "945629"
        assert first["url"] == "https://www.pap.hacienda.gob.es/bdnstrans/GE/es/bdnstrans/convocatorias/945629"
        assert first["title"].startswith("RESOLUCIÓN de 30 de noviembre de 2026, de la dirección general de LABORA")
        assert first["organizing_body"] == "DIRECCIÓN GENERAL DE EMPLEO Y FORMACIÓN"
        assert first["region"] == "ES52 - COMUNIDAD VALENCIANA"  # the regiones de impacto of the detail
        assert first["registered_date"] == date(2026, 11, 30)
        assert first["opening_date"] == date(2027, 1, 19)
        assert first["deadline_date"] == date(2027, 2, 9)
        assert first["amount"] == 16000000
        assert first["currency"] == "EUR"
        assert first["summary"] == "Fomento del Empleo"
        assert first["open_ended"] is False
        # An ordinary call: open inside its application period (2027-01-19 → 2027-02-09), not before it — «Próxima», not «Cerrada» (T-305).
        assert first["open_for_applications"] is False
        assert first["status"] == "Próxima"

    def test_a_call_is_open_inside_its_application_period(self, etl, tree, page, detail):
        with _bdns(etl, tree, page, detail), _on("2027-02-01"):
            first = fetch_gva_calls(etl)[0]

        assert first["open_for_applications"] is True
        assert first["status"] == "Abierta"

    def test_a_call_without_detail_keeps_what_the_list_publishes(self, etl, tree, page, detail):
        with _bdns(etl, tree, page, detail):
            second = fetch_gva_calls(etl)[1]

        assert second["bdns_id"] == "945610"
        assert second["registered_date"] == date(2026, 11, 30)
        assert second["organizing_body"] == "SECRETARIA AUTONÓMICA DE EMPLEO"
        assert second["region"] == "COMUNITAT VALENCIANA"  # nivel2 of the list item
        assert second["deadline_date"] is None
        assert second["amount"] is None
        assert second["open_for_applications"] is None  # never guessed
        assert second["status"] is None

    def test_asks_bdns_for_the_regions_organs_newest_first(self, etl, tree, page, detail):
        with _bdns(etl, tree, page, detail) as get_json:
            fetch_gva_calls(etl)

        requests = _requests(get_json)
        calls = [params for url, params in requests if "busqueda" in url]
        assert len(calls) == 1  # a short page is the last one
        assert calls[0] == {"page": 0, "pageSize": 50, "order": "fechaRecepcion", "direccion": "desc", "organos": ",".join(str(organ_id) for organ_id in REGION_ORGANS)}  # codespell:ignore direccion
        assert _detail_lookups(get_json) == [item["numeroConvocatoria"] for item in page["content"]]  # newest first
        assert sum(1 for url, _ in requests if url == ORGANS_URL) == 1  # the tree is read once per run

    def test_details_are_capped_to_the_newest_calls(self, etl, tree, page, detail):
        with patch("src.etl.spanish_public_aid.gva_convocatorias_etl.GVA_MAX_DETAILS", 2), _bdns(etl, tree, page, None) as get_json:
            records = fetch_gva_calls(etl)

        assert _detail_lookups(get_json) == ["945629", "945610"]
        assert all(record["deadline_date"] is None for record in records)  # "No Content" is not an error

    def test_reads_the_next_page_only_while_the_last_one_was_full(self, etl, tree, page):
        item = page["content"][0]
        with (
            patch.object(etl, "get_json", return_value=tree),
            patch.object(_portal_base, "bdns_calls_page", side_effect=[[item] * 50, [item, item]]) as calls,
            patch.object(_portal_base, "bdns_call_detail", return_value={}) as details,
        ):
            records = fetch_gva_calls(etl)

        assert [call.kwargs["page"] for call in calls.call_args_list] == [0, 1]
        assert all(call.kwargs["organos"] == REGION_ORGANS for call in calls.call_args_list)
        assert len(records) == 52
        assert details.call_count == GVA_MAX_DETAILS == 25
        assert GVA_MAX_PAGES == 2

    def test_a_short_first_page_stops_there(self, etl, tree, page):
        item = page["content"][0]
        with patch.object(etl, "get_json", return_value=tree), patch.object(_portal_base, "bdns_calls_page", return_value=[item]) as calls, patch.object(_portal_base, "bdns_call_detail", return_value={}):
            assert len(fetch_gva_calls(etl)) == 1
        assert calls.call_count == 1

    def test_items_that_name_another_region_are_dropped(self, etl, tree, page):
        foreign = {**page["content"][1], "numeroConvocatoria": "940001", "nivel2": "ANDALUCÍA"}
        mixed = {**page, "content": [foreign, *page["content"]]}
        with _bdns(etl, tree, mixed, None):
            records = fetch_gva_calls(etl)

        assert len(records) == len(page["content"])
        assert "940001" not in {record["bdns_id"] for record in records}

    def test_an_item_that_names_the_region_in_spanish_stays(self, etl, tree, page):
        in_spanish = {**page["content"][1], "numeroConvocatoria": "940002", "nivel2": "Comunidad Valenciana"}
        mixed = {**page, "content": [in_spanish, *page["content"]]}
        with _bdns(etl, tree, mixed, None):
            records = fetch_gva_calls(etl)
        assert "940002" in {record["bdns_id"] for record in records}

    def test_an_item_without_the_region_marked_stays(self, etl, tree, page):
        # The ids of the organs already say the region; an item BDNS sends without nivel2 is kept, not guessed away.
        unmarked = {**page["content"][1], "numeroConvocatoria": "940003", "nivel2": None}
        mixed = {**page, "content": [unmarked, *page["content"]]}
        with _bdns(etl, tree, mixed, None):
            records = fetch_gva_calls(etl)
        assert len(records) == len(page["content"]) + 1

    def test_items_without_title_or_number_are_dropped(self, etl, tree):
        items = [{"numeroConvocatoria": "1", "descripcion": "Call", "nivel2": "COMUNITAT VALENCIANA"}, {"numeroConvocatoria": "", "descripcion": "No number"}, {"numeroConvocatoria": "3"}]
        with patch.object(etl, "get_json", return_value=tree), patch.object(_portal_base, "bdns_calls_page", return_value=items), patch.object(_portal_base, "bdns_call_detail", return_value={}):
            records = fetch_gva_calls(etl)
        assert [record["bdns_id"] for record in records] == ["1"]


class TestRun:
    def test_run_writes_the_latest_file_in_the_temp_root(self, etl, tree, page, detail):
        with _bdns(etl, tree, page, detail), _on("2026-12-01"):
            metrics = etl.run()

        assert metrics.records_loaded == len(page["content"])
        assert etl.latest_file == Path(get_settings().project_root) / LATEST_FILE
        payload = json.loads(etl.latest_file.read_text(encoding="utf-8"))
        metadata = payload["metadata"]
        assert {key: metadata[key] for key in metadata if key != "generated_at"} == {
            "component": "spanish_public_aid_gva_convocatorias",
            "portal": "gva-convocatorias",
            "territory": "comunidad_valenciana",
            "source_name": GVA_SOURCE_NAME,
            "counts": {"convocatoria": len(page["content"]), "concesion": 0},
            "attribution": BDNS_ATTRIBUTION,
        }
        first = next(item for item in payload["items"] if item["bdns_id"] == "945629")
        assert first["deadline_date"] == "2027-02-09"
        assert first["amount"] == 16000000.0
        assert first["published_date"] == "2026-11-30"  # what the freshness watcher ages
        assert sorted(path.name for path in etl.latest_file.parent.glob("spanish_public_aid_gva_convocatorias_2*.json"))  # the stamped copy

    def test_a_refusal_fails_the_run_and_writes_nothing(self, etl):
        with patch.object(etl, "get_json", side_effect=PortalRefusedError("HTTP 403")) as get_json:
            assert run_portal(etl) == 1
        assert get_json.call_count == 1  # a 4xx is never retried
        assert not etl.latest_file.exists()

    def test_an_unreachable_bdns_fails_the_run(self, etl):
        with patch.object(etl, "get_json", side_effect=PortalUnavailableError("unreachable after 2 attempts")):
            assert run_portal(etl) == 1
        assert not etl.latest_file.exists()

    def test_an_empty_answer_keeps_the_previous_file_and_fails_at_the_third_in_a_row(self, etl, tree, page, detail):
        """T-308: one convention for the eight portals. An empty run exits 0 and keeps the previous file; the streak
        rule of BaseETL (T-214) fails the third in a row. Until 2026-12-02 this portal failed at once."""
        with _bdns(etl, tree, page, detail):
            assert run_portal(etl) == 0
        before = etl.latest_file.read_text(encoding="utf-8")
        empty = {**page, "content": [], "numberOfElements": 0, "empty": True, "last": True}
        for streak in (1, 2):
            with _bdns(etl, tree, empty, None), patch.object(etl.logger, "error") as error, patch.object(etl.logger, "warning") as warning:
                assert run_portal(etl) == 0
            assert etl.latest_file.read_text(encoding="utf-8") == before
            assert error.call_count == 0  # a warning names the streak; an error comes with the failure
            assert any(f"loaded no records ({streak} of 3 runs in a row" in str(call.args[0]) for call in warning.call_args_list)
        with _bdns(etl, tree, empty, None) as get_json, patch.object(etl.logger, "error") as error:
            assert run_portal(etl) == 1
        assert sum(1 for url, _ in _requests(get_json) if "busqueda" in url) == 1
        assert etl.latest_file.read_text(encoding="utf-8") == before
        assert "loaded no records for 3 runs in a row" in " ".join(str(arg) for arg in error.call_args_list[-1].args)

    def test_an_open_circuit_breaker_skips_the_run(self, etl, tree, page, detail):
        """``BaseETL.run()`` returns from an open breaker without raising, as in every ETL: exit 0, BDNS not asked, file kept."""
        with _bdns(etl, tree, page, detail):
            assert run_portal(etl) == 0
        before = etl.latest_file.read_text(encoding="utf-8")
        etl.circuit_breaker.state.is_open = True
        etl.circuit_breaker.state.recovery_time = datetime.utcnow() + timedelta(minutes=30)  # naive UTC, as the breaker stores it
        with _bdns(etl, tree, page, detail) as get_json:
            assert run_portal(etl) == 0
        assert get_json.call_count == 0  # BDNS is not asked while the breaker is open
        assert etl.latest_file.read_text(encoding="utf-8") == before

    def test_the_script_entry_point_follows_the_convention(self):
        with patch.object(GvaConvocatoriasETL, "extract", return_value=[]):
            assert main() == 0  # read, nothing brought: the streak rule says when that fails
        with patch.object(GvaConvocatoriasETL, "extract", side_effect=PortalRefusedError("HTTP 403")):
            assert main() == 1


class TestConsumers:
    """The file reaches the Ayudas tab and the API as the other portals' files do, without a change to either."""

    @pytest.fixture()
    def written(self, etl, tree, page, detail) -> GvaConvocatoriasETL:
        with _bdns(etl, tree, page, detail), _on("2026-12-01"):
            assert run_portal(etl) == 0
        return etl

    def test_the_tab_lists_the_calls_under_their_territory_and_source(self, written, monkeypatch):
        files = {"gva_convocatorias": {"name": GVA_SOURCE_NAME, "path": written.latest_file, "territory": AidTerritory.COMUNITAT_VALENCIANA.value}}
        monkeypatch.setattr(tab, "AID_FILES", files)
        monkeypatch.setattr(tab, "AID_REPOSITORIES", {key: tab.AidRecordsRepository(key, entry["path"], entry["territory"]) for key, entry in files.items()})

        records, status = tab.load_aid_records()

        assert status["gva_convocatorias"]["count"] == 8 and status["gva_convocatorias"]["error"] is None
        assert {record["source_key"] for record in records} == {"gva_convocatorias"}
        assert tab._source_options(records) == [{"label": "Todas las fuentes", "value": "all"}, {"label": f"{GVA_SOURCE_NAME} (8)", "value": GVA_SOURCE_NAME}]
        assert {"label": "Comunitat Valenciana (8)", "value": "comunidad_valenciana"} in tab._territory_options(records)
        shown = tab.apply_filters(records, territory="comunidad_valenciana", kind="convocatoria", source=GVA_SOURCE_NAME)
        assert len(shown) == 8
        flat = _texts(tab.build_aids_table(tab.sort_records(shown), today=date(2026, 12, 1)))
        assert any(text.startswith("RESOLUCIÓN de 30 de noviembre de 2026, de la dirección general de LABORA") for text in flat)
        assert "DIRECCIÓN GENERAL DE EMPLEO Y FORMACIÓN" in flat and "ES52 - COMUNIDAD VALENCIANA" in flat
        assert "Próxima" in flat and "Abre el 19/01/2027 · en 49 días" in flat  # the period has not started: upcoming, not closed (T-305)
        assert "Fin de plazo 09/02/2027" in flat and "Registro 30/11/2026" in flat
        assert "16.000.000 €" in flat
        assert flat.count(GVA_SOURCE_NAME) == 8 and flat.count("BDNS 945629") == 1
        assert flat.count("Comunitat Valenciana") == 8 and flat.count("Convocatoria") == 8

    def test_the_api_returns_the_calls_under_their_source_key(self, written, monkeypatch):
        monkeypatch.setattr(public_api, "_get_data_dir", lambda: Path(get_settings().project_root) / "data")
        client = TestClient(app)

        response = client.get("/api/v1/spanish-aid/records", params={"source": "gva_convocatorias"})
        assert response.status_code == 200
        body = response.json()
        assert body["count"] == 8
        assert {item["source"] for item in body["items"]} == {"gva_convocatorias"}
        assert {item["territory"] for item in body["items"]} == {"comunidad_valenciana"} and {item["kind"] for item in body["items"]} == {"convocatoria"}
        assert body["attribution"] == BDNS_ATTRIBUTION and body["legal_notice"] == BDNS_LEGAL_NOTICE_URL
        first = next(item for item in body["items"] if item["bdns_id"] == "945629")
        assert first["deadline_date"] == "2027-02-09" and first["amount"] == 16000000.0 and first["url"].endswith("/convocatorias/945629")
        narrowed = client.get("/api/v1/spanish-aid/records", params={"territory": "comunidad_valenciana", "kind": "convocatoria", "source": "gva_convocatorias", "q": "ferias tomates"}).json()
        assert narrowed["count"] == 3 and narrowed["attribution"] == BDNS_ATTRIBUTION
        assert client.get("/api/v1/spanish-aid/records", params={"source": "gva_convocatorias", "open_only": "true"}).json()["count"] == 0
        assert client.get("/api/v1/spanish-aid/records", params={"source": "gva_convocatorias", "territory": "espana"}).json()["count"] == 0
