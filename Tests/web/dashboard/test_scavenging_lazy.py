"""The Scavenging tab builds one subtab at a time, when it is opened (T-170).

The tab used to render the first page of every source and put every file whole into a ``dcc.Store``: with the
production sources the first response was 3.9 MB, for the one subtab in view. Now the layout holds a shell per
source (search bar, pager, empty results container) and a dispatcher on the subtab bar marks the open subtab; only
its controller builds a page, and nothing is sent again when a subtab is opened a second time.

The callbacks are called the way the browser calls them, POST /_dash-update-component on a Dash app through Flask's
test client, so what ``dash.ctx`` holds is Dash's own and not a mock. What the renderer does on top (it refuses to
fire a callback whose input is not in the page) is covered by keeping every input of every controller in the layout.
Fixtures only: the source files live under tmp_path.
"""

import json
import re
from pathlib import Path

import dash
import dash_bootstrap_components as dbc
import pytest
from dash import dcc

import src.web.dashboard.components.scavenging_tab as tab

ALPHA, AUDIBLE, COURSES = "alpha", "audible", "courses"
SID_A, SID_B = "scavenging-search-alpha", "scavenging-search-audible"
SID_COURSES = "scavenging-search-courses"
TAB_BAR = "scavenging-main-tabs"


# ---------------------------------------------------------------------------
# Fixtures and small readers of component trees
# ---------------------------------------------------------------------------


def _records(count: int, prefix: str = "Item") -> list[dict]:
    """``count`` records whose dates rise strictly with their index: newest first is the reverse of the file order."""
    return [
        {
            "title": f"{prefix} {n:03d}",
            "link": f"https://example.com/{prefix}/{n:03d}",
            "published": f"2026-11-{1 + n // 24:02d}T{n % 24:02d}:00:00",
            "summary": f"summary {prefix} {n:03d}",
            "category": "any",
            "source": "any",
        }
        for n in range(count)
    ]


def _write(path: Path, payload) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def _canonical(root: Path, key: str) -> Path:
    return root / key / "output" / f"{key}_latest.json"


def _config(key: str, path: Path, label: str | None = None, **extra) -> dict:
    return {"key": key, "label": label or key.capitalize(), "category": key, "paths": [str(path)], **extra}


def _walk(node):
    """Yield every node of a Dash component tree, strings included."""
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    for child in children if isinstance(children, (list, tuple)) else [children]:
        yield from _walk(child)


def _by_id(root, component_id) -> list:
    return [node for node in _walk(root) if getattr(node, "id", None) == component_id]


def _ids(root) -> set[str]:
    return {node.id for node in _walk(root) if isinstance(getattr(node, "id", None), str)}


def _texts(root) -> str:
    return " ".join(node for node in _walk(root) if isinstance(node, str))


def _tables(root) -> list:
    return [node for node in _walk(root) if isinstance(node, dbc.Table)]


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    """Three sources: alpha (5 records, one page), audible (250 records, three pages) and courses (no file yet)."""
    _write(_canonical(tmp_path, ALPHA), _records(5, "Alpha"))
    _write(_canonical(tmp_path, AUDIBLE), _records(250))
    monkeypatch.setattr(
        tab, "SCAVENGING_SOURCES", [_config(ALPHA, _canonical(tmp_path, ALPHA), "Alpha"), _config(COURSES, _canonical(tmp_path, COURSES), "Courses"), _config(AUDIBLE, _canonical(tmp_path, AUDIBLE), "Audible")]
    )
    return tmp_path


def _app(layout=None) -> dash.Dash:
    app = dash.Dash("test-scavenging-lazy", external_stylesheets=[dbc.themes.BOOTSTRAP])
    app.layout = layout if layout is not None else tab.render_scavenging_tab()
    tab.register_scavenging_callbacks(app)
    return app


# ---------------------------------------------------------------------------
# Calling the callbacks as the browser does
# ---------------------------------------------------------------------------


def _callback(app, marker: str) -> dict:
    """The callback whose output spec contains ``marker``, as the app lists it for the renderer."""
    return next(cb for cb in app._callback_list if marker in cb["output"])


def _output_ids(cb) -> list[str]:
    """Component ids of what a callback writes, read from the spec string the app lists."""
    spec = str(cb["output"])
    if spec.startswith(".."):
        return [part.rsplit(".", 1)[0] for part in spec[2:-2].split("...")]
    return [spec.rsplit(".", 1)[0]]


def _outputs_of(cb) -> list[dict]:
    """What a callback writes, as ``id.prop`` parts: several for a multi-output, one otherwise.

    The output string of a duplicate output carries its ``@…`` suffix; the property the request lists does not.
    """
    if cb["output"].startswith(".."):
        return [dict(zip(("id", "property"), part.rsplit(".", 1), strict=True)) for part in cb["output"][2:-2].split("...")]
    ident, prop = re.sub(r"@\w+$", "", cb["output"]).rsplit(".", 1)
    return [{"id": ident, "property": prop}]


def _post(app, cb, inputs: list, changed=(), states=None) -> dict:
    """Call ``cb`` as the browser does and return the outputs it changed, as ``id.prop`` keys: none when it prevented the update."""
    outputs = _outputs_of(cb)
    # A single output goes as one dict: given a list of one, the server takes it for a group and wants a list back.
    listed = outputs if cb["output"].startswith("..") else outputs[0]
    body = {"output": cb["output"], "outputs": listed, "inputs": inputs, "changedPropIds": list(changed), "state": states if states is not None else [{**spec, "value": None} for spec in cb["state"]]}
    response = app.server.test_client().post("/_dash-update-component", json=body)
    assert response.status_code in (200, 204), response.get_data(as_text=True)[-800:]  # 204: every output was prevented
    if response.status_code == 204:
        return {}
    answered = response.get_json()["response"]
    changed_props = {}
    for output in outputs:
        # Dash nests each value under the id of its component: {"the-id": {"data": 1}}.
        value = answered.get(output["id"])
        if isinstance(value, dict) and output["property"] in value:
            value = value[output["property"]]
        if value is not None:
            changed_props[f"{output['id']}.{output['property']}"] = value
    return changed_props


def _entry(component_id: str, prop: str, value) -> dict:
    return {"id": component_id, "property": prop, "value": value}


def _open(app, subtab_id: str) -> dict:
    """The browser telling the dispatcher that the subtab bar now shows ``subtab_id``."""
    return _post(app, _callback(app, "-activate.data"), [_entry(TAB_BAR, "active_tab", subtab_id)], [f"{TAB_BAR}.active_tab"])


def _fire(app, search_id: str, *, term="", page=None, activate=0, clicks=(None, None), changed="") -> dict:
    """The controller of ``search_id`` with its inputs as they are, woken by ``changed`` (an ``id.prop`` key) or by nothing."""
    inputs = [_entry(search_id, "value", term), _entry(f"{search_id}-prev", "n_clicks", clicks[0]), _entry(f"{search_id}-next", "n_clicks", clicks[1]), _entry(f"{search_id}-activate", "data", activate)]
    return _post(app, _callback(app, f"{search_id}-results.children"), inputs, [changed] if changed else [], [_entry(f"{search_id}-page", "data", page)])


def _json_all(node):
    """Every dict of a component tree as Dash serialized it for the response."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _json_all(value)
    elif isinstance(node, list):
        for item in node:
            yield from _json_all(item)


def _json_text(node, shown: bool = False) -> str:
    """What Dash will show in a serialized component tree: the strings under a ``children`` key, not the other props."""
    if isinstance(node, str):
        return node if shown else ""
    if isinstance(node, list):
        return " ".join(_json_text(item, shown) for item in node)
    if isinstance(node, dict):
        return " ".join(_json_text(value, shown or key == "children") for key, value in node.items() if key in ("children", "props"))
    return ""


def _json_rows(node) -> int:
    """Rows of the serialized tables in ``node``: one ``Tr`` per row, and one more per table for the header."""
    nodes = list(_json_all(node))
    return sum(node.get("type") == "Tr" for node in nodes) - sum(node.get("type") == "Table" for node in nodes)


def _json_prop(node, prop: str):
    return node["props"].get(prop)


# ---------------------------------------------------------------------------
# Layout: a shell per source, nothing of the records
# ---------------------------------------------------------------------------


def test_the_layout_holds_a_shell_per_source_and_neither_record_nor_table(root):
    layout = tab.render_scavenging_tab()

    assert _tables(layout) == []
    assert "Alpha 004" not in _texts(layout) and "summary Item" not in _texts(layout)
    for search_id in (SID_A, SID_B):
        assert _by_id(layout, f"{search_id}-data") == []  # the whole file no longer travels with the layout
        assert _by_id(layout, f"{search_id}-page")[0].data is None  # empty until the page is first built
        assert _by_id(layout, f"{search_id}-activate")[0].data == 0
        assert _texts(_by_id(layout, f"{search_id}-results")[0]) == ""  # empty until its controller fills it: the spinner of the zone says the rest (T-521)
    assert _by_id(layout, SID_COURSES) == []  # no file yet, so no subtab


def _layout_bytes(tmp_path, monkeypatch, count: int) -> int:
    path = tmp_path / AUDIBLE / "output" / "audible_releases_latest.json"
    _write(path, _records(count))
    monkeypatch.setattr(tab, "SCAVENGING_SOURCES", [_config(AUDIBLE, path)])
    return len(_app().server.test_client().get("/_dash-layout").data)


def test_the_size_of_the_layout_does_not_follow_the_size_of_the_sources(tmp_path, monkeypatch):
    small = _layout_bytes(tmp_path, monkeypatch, 5)
    large = _layout_bytes(tmp_path, monkeypatch, 250)

    assert small == large
    assert large < 40_000  # one page of 100 rows is about 170,000 bytes: no table is in there


def test_subtabs_keep_their_labels_ids_order_and_the_first_stays_open(tmp_path, monkeypatch):
    sources = []
    for key, label in ((AUDIBLE, "Audible"), (ALPHA, "Alpha"), ("gumroad_free", "Gumroad free")):
        path = tmp_path / key / "output" / "latest.json"
        _write(path, _records(5))
        sources.append(_config(key, path, label))
    monkeypatch.setattr(tab, "SCAVENGING_SOURCES", sources)

    bar = _by_id(tab.render_scavenging_tab(), TAB_BAR)[0]

    assert bar.id == "scavenging-main-tabs"
    assert [subtab.label for subtab in bar.children] == ["Alpha", "Audible", "Gumroad free"]  # by key, as before
    assert [subtab.tab_id for subtab in bar.children] == ["tab-scavenging-alpha", "tab-scavenging-audible", "tab-scavenging-gumroad_free"]
    assert bar.active_tab == "tab-scavenging-alpha"


def test_search_boxes_wait_for_a_pause_in_typing(root):
    boxes = [node for node in _walk(tab.render_scavenging_tab()) if isinstance(node, dbc.Input) and str(getattr(node, "id", "")).startswith("scavenging-search-")]

    assert len(boxes) == 2
    assert {box.debounce for box in boxes} == {tab.SCAVENGING_SEARCH_DEBOUNCE_MS}


def test_a_subtab_that_fits_on_one_page_keeps_prev_and_next_in_the_page(root):
    # Five records show no pager, but its buttons have to exist: the controller listens to them, and Dash refuses to
    # fire a callback whose input is not in the page. While the bar was removed for one page of records, the search
    # box of those subtabs did nothing.
    pager = _by_id(tab.render_scavenging_tab(), f"{SID_A}-pager")[0]

    assert [button.id for button in _walk(pager) if isinstance(button, dbc.Button)] == [f"{SID_A}-prev", f"{SID_A}-next"]


def test_every_input_of_every_controller_is_in_the_layout(root):
    layout = tab.render_scavenging_tab()
    app = _app(layout)
    in_page = _ids(layout)
    controllers = [cb for cb in app._callback_list if "-results.children" in cb["output"]]

    assert {cb["inputs"][0]["id"] for cb in controllers} == {SID_A, SID_B, SID_COURSES}  # one per live source, file or not
    for cb in controllers:
        if cb["inputs"][0]["id"] not in in_page:
            continue  # courses: no file, so no subtab to control yet
        assert all(spec["id"] in in_page for spec in cb["inputs"] + cb["state"]), cb["output"]


# ---------------------------------------------------------------------------
# Wiring: one dispatcher on the bar, idle until its subtab is opened
# ---------------------------------------------------------------------------


def test_only_the_dispatcher_listens_to_the_subtab_bar(root):
    app = _app()
    listening = [cb for cb in app._callback_list if {"id": TAB_BAR, "property": "active_tab"} in cb["inputs"]]

    assert len(listening) == 1
    assert _output_ids(listening[0]) == [f"{SID_A}-activate", f"{SID_COURSES}-activate", f"{SID_B}-activate"]  # every live source, file or not
    assert listening[0]["prevent_initial_call"] is False  # it also runs when the tab first renders, to open the subtab in view


def test_activation_marks_only_the_open_subtab(root):
    assert tab._scavenging_activation("tab-scavenging-alpha") == (1, dash.no_update, dash.no_update)
    assert tab._scavenging_activation("tab-scavenging-courses") == (dash.no_update, 1, dash.no_update)
    assert tab._scavenging_activation("tab-scavenging-elsewhere") == (dash.no_update, dash.no_update, dash.no_update)


def test_opening_the_tab_builds_the_first_subtab_and_only_that_one(root):
    app = _app()

    assert _open(app, "tab-scavenging-alpha") == {f"{SID_A}-activate.data": 1}

    built = _fire(app, SID_A, activate=1, changed=f"{SID_A}-activate.data")
    assert _json_rows(built[f"{SID_A}-results.children"]) == 5
    assert "Alpha 004" in _json_text(built[f"{SID_A}-results.children"]) and "Alpha 003" in _json_text(built[f"{SID_A}-results.children"])  # newest first
    assert built[f"{SID_A}-page.data"] == 1
    assert _json_prop(built[f"{SID_A}-pager.children"], "hidden") is True  # five records fit on one page: no pager shown

    # The other shell arrives in the same response as what its controller writes, and the dispatcher leaves its store
    # alone; shown its new components, that controller has nothing to do.
    assert _fire(app, SID_B) == {}


def test_a_subtab_is_built_when_it_is_first_opened_and_kept_afterwards(root):
    app = _app()
    _open(app, "tab-scavenging-alpha")
    _fire(app, SID_A, activate=1, changed=f"{SID_A}-activate.data")

    assert _open(app, "tab-scavenging-audible") == {f"{SID_B}-activate.data": 1}  # Alpha's store is left alone, so its controller is not woken

    first = _fire(app, SID_B, activate=1, changed=f"{SID_B}-activate.data")
    assert _json_rows(first[f"{SID_B}-results.children"]) == tab.MAX_ITEMS_PER_TAB
    assert "Item 249" in _json_text(first[f"{SID_B}-results.children"]) and "Item 149" not in _json_text(first[f"{SID_B}-results.children"])
    assert _json_text(first[f"{SID_B}-pager.children"]) == "« Anterior Mostrando 100 de 250 · Página 1 de 3 Siguiente »"
    assert first[f"{SID_B}-page.data"] == 1

    # Back to a subtab that already has its table, with the stores as the page holds them: the dispatcher leaves
    # every store alone, so nothing is sent again. (``_open`` sends no states: asked blind, the dispatcher answers 1.)
    stores = [_entry(f"{SID_A}-activate", "data", 1), _entry(f"{SID_COURSES}-activate", "data", None), _entry(f"{SID_B}-activate", "data", 1)]
    assert _post(app, _callback(app, "-activate.data"), [_entry(TAB_BAR, "active_tab", "tab-scavenging-audible")], [f"{TAB_BAR}.active_tab"], stores) == {}
    assert _open(app, "tab-scavenging-audible") == {f"{SID_B}-activate.data": 1}
    assert _fire(app, SID_B, activate=1, page=1, changed=f"{SID_B}-activate.data") == {}  # and a controller woken by its own store stays idle


def test_next_prev_and_search_go_through_the_endpoint(root):
    app = _app()
    _open(app, "tab-scavenging-audible")
    _fire(app, SID_B, activate=1, changed=f"{SID_B}-activate.data")

    second = _fire(app, SID_B, activate=1, page=1, clicks=(None, 1), changed=f"{SID_B}-next.n_clicks")
    assert "Item 149" in _json_text(second[f"{SID_B}-results.children"]) and "Item 249" not in _json_text(second[f"{SID_B}-results.children"])
    assert second[f"{SID_B}-page.data"] == 2
    assert _json_text(second[f"{SID_B}-pager.children"]) == "« Anterior Mostrando 100 de 250 · Página 2 de 3 Siguiente »"

    third = _fire(app, SID_B, activate=1, page=2, clicks=(None, 2), changed=f"{SID_B}-next.n_clicks")
    assert _json_rows(third[f"{SID_B}-results.children"]) == 50
    assert "Item 000" in _json_text(third[f"{SID_B}-results.children"])
    assert third[f"{SID_B}-page.data"] == 3
    assert _json_text(third[f"{SID_B}-pager.children"]) == "« Anterior Mostrando 50 de 250 · Página 3 de 3 Siguiente »"

    back = _fire(app, SID_B, activate=1, page=3, clicks=(1, 2), changed=f"{SID_B}-prev.n_clicks")
    assert back[f"{SID_B}-page.data"] == 2

    # A search starts over on the first page, even from the last one.
    found = _fire(app, SID_B, term="Item 12", activate=1, page=3, clicks=(1, 2), changed=f"{SID_B}.value")
    assert found[f"{SID_B}-page.data"] == 1
    assert _json_rows(found[f"{SID_B}-results.children"]) == 10
    assert "⛏️ 10 resultados para «Item 12»" in _json_text(found[f"{SID_B}-results.children"])
    assert _json_prop(found[f"{SID_B}-pager.children"], "hidden") is True

    many = _fire(app, SID_B, term="summary", activate=1, page=1, clicks=(1, 2), changed=f"{SID_B}.value")
    assert many[f"{SID_B}-page.data"] == 1
    assert _json_text(many[f"{SID_B}-pager.children"]) == "« Anterior Mostrando 100 de 250 · Página 1 de 3 Siguiente »"


def test_the_search_box_of_a_subtab_without_pages_works(root):
    # Regression. The pager of a source of 100 records or fewer used to be left out of the page, and with it both of
    # its buttons. The controller listens to them, and Dash never fires a callback whose Input is not in the page, so
    # the search box of those subtabs did nothing, from T-150 until this rebuild.
    app = _app()
    _open(app, "tab-scavenging-alpha")
    _fire(app, SID_A, activate=1, changed=f"{SID_A}-activate.data")

    found = _fire(app, SID_A, term="Alpha 003", activate=1, page=1, changed=f"{SID_A}.value")
    assert _json_rows(found[f"{SID_A}-results.children"]) == 1
    assert "⛏️ 1 resultados para «Alpha 003»" in _json_text(found[f"{SID_A}-results.children"])
    assert "Alpha 002" not in _json_text(found[f"{SID_A}-results.children"])
    assert _json_prop(found[f"{SID_A}-pager.children"], "hidden") is True  # and the buttons are still in the page


def test_the_clear_button_empties_the_box_and_that_builds_the_first_page_again(root):
    app = _app()
    _open(app, "tab-scavenging-audible")
    _fire(app, SID_B, activate=1, changed=f"{SID_B}-activate.data")
    _fire(app, SID_B, term="Item 12", activate=1, page=1, changed=f"{SID_B}.value")

    # The clear button is a callback of its own; it writes the search box, and the controller runs on the new value.
    assert _post(app, _callback(app, f"{SID_B}.value"), [_entry(f"{SID_B}-clear", "n_clicks", 1)], [f"{SID_B}-clear.n_clicks"]) == {f"{SID_B}.value": ""}
    cleared = _fire(app, SID_B, activate=1, page=1, clicks=(1, 1), changed=f"{SID_B}.value")
    assert _json_rows(cleared[f"{SID_B}-results.children"]) == tab.MAX_ITEMS_PER_TAB
    assert "Found" not in _json_text(cleared[f"{SID_B}-results.children"])
    assert cleared[f"{SID_B}-page.data"] == 1


# ---------------------------------------------------------------------------
# Sources that change under the tab
# ---------------------------------------------------------------------------


def test_a_source_whose_file_appears_later_gets_its_subtab_and_its_controller(root):
    app = _app()  # registered while courses has no file
    assert SID_COURSES not in _ids(tab.render_scavenging_tab())

    _write(_canonical(root, COURSES), _records(7, "Course"))
    assert SID_COURSES in _ids(tab.render_scavenging_tab())  # the tab renders it from now on
    assert _open(app, "tab-scavenging-courses") == {f"{SID_COURSES}-activate.data": 1}  # and the dispatcher registered at startup already knew it
    built = _fire(app, SID_COURSES, activate=1, changed=f"{SID_COURSES}-activate.data")
    assert _json_rows(built[f"{SID_COURSES}-results.children"]) == 7


def test_an_unreadable_file_shows_the_quiet_empty_state_and_no_loading_pager(tmp_path, monkeypatch):
    path = tmp_path / ALPHA / "output" / "entries.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(tab, "SCAVENGING_SOURCES", [_config(ALPHA, path)])
    app = _app()
    _open(app, "tab-scavenging-alpha")

    built = _fire(app, SID_A, activate=1, changed=f"{SID_A}-activate.data")
    assert "Sin datos." in _json_text(built[f"{SID_A}-results.children"])
    assert "Loading" not in _json_text(built[f"{SID_A}-pager.children"])
    assert _json_prop(built[f"{SID_A}-pager.children"], "hidden") is True
    assert built[f"{SID_A}-page.data"] == 1


def test_without_any_file_the_tab_says_so_and_holds_no_bar(tmp_path, monkeypatch):
    monkeypatch.setattr(tab, "SCAVENGING_SOURCES", [_config(COURSES, _canonical(tmp_path, COURSES), "Courses")])

    layout = tab.render_scavenging_tab()

    assert "No hay datos de ofertas todavía. Ejecuta los ETL." in _texts(layout) and "🛒 Shopping + Scavenging" in _texts(layout)
    assert _by_id(layout, TAB_BAR) == [] and _by_id(layout, f"{SID_COURSES}-activate") == []  # nothing to open, so no dispatcher target either


# ---------------------------------------------------------------------------
# Epic free: the offers of the week as its ETL writes them (T-157)
# ---------------------------------------------------------------------------

EPIC = "epic_free"
SID_EPIC = f"scavenging-search-{EPIC}"
EPIC_ANSWER = Path(__file__).resolve().parents[2] / "etl" / "fixtures" / "freetokeep_epic_pc_offers.json"  # the mirror's answer of 2026-12-01


def _real_source(key: str, path: Path) -> dict:
    """An entry of the real configuration, pointed at a file under tmp_path."""
    (source,) = [source for source in tab.SCAVENGING_SOURCES if source["key"] == key]
    return {**source, "paths": [str(path)]}


def test_the_epic_subtab_shows_the_offers_of_the_week_and_when_they_end(tmp_path, monkeypatch):
    """Built over the saved real answer: no note any more, a table with the three offers and their dates in Spanish."""
    from src.etl.goldigging.epic_free_games_etl import build_records

    path = tmp_path / "epic_free_games" / "output" / "epic_free_games_latest.json"
    _write(path, build_records(json.loads(EPIC_ANSWER.read_text(encoding="utf-8")), now_iso="2026-12-01T03:00:00+00:00"))
    monkeypatch.setattr(tab, "SCAVENGING_SOURCES", [_real_source(EPIC, path)])
    app = _app()

    bar = _by_id(tab.render_scavenging_tab(), TAB_BAR)[0]
    assert [subtab.label for subtab in bar.children] == ["Epic free"] and _ids(bar.children[0]) >= {SID_EPIC, f"{SID_EPIC}-page", f"{SID_EPIC}-results"}  # a shell, not a note

    _open(app, "tab-scavenging-epic_free")
    page = _fire(app, SID_EPIC, activate=1, changed=f"{SID_EPIC}-activate.data")
    shown = _json_text(page[f"{SID_EPIC}-results.children"])
    assert _json_rows(page[f"{SID_EPIC}-results.children"]) == 3
    assert "Bread and Fred" in shown and "Firestone – Idle Clicker Online RPG" in shown and "Contractor: The Clean Up Part II" in shown
    assert shown.count("2026-12-03 16:00 UTC") == 2 and "Epic Games Store: gratis hasta 2026-12-02 10:00 UTC · Precio habitual: $3.99" in shown  # the end date, in the summary
    assert shown.count("2026-11-26 16:00 UTC") == 2 and "2026-11-17 10:00 UTC" in shown  # the Fecha column: the day each offer opened
    assert "Gratis" in shown and "JUEGO" in shown and "Fuente: Epic Games Store (vía Free To Keep)" in shown
    assert "En pausa" not in shown


def test_the_epic_subtab_says_sin_datos_when_the_mirror_lists_no_offer(tmp_path, monkeypatch):
    """A week with nothing to claim is a good run that writes an empty list: the subtab then says «Sin datos.»."""
    path = tmp_path / "epic_free_games" / "output" / "epic_free_games_latest.json"
    _write(path, [])
    monkeypatch.setattr(tab, "SCAVENGING_SOURCES", [_real_source(EPIC, path)])
    app = _app()

    assert _by_id(tab.render_scavenging_tab(), TAB_BAR)[0].children[0].label == "Epic free"
    _open(app, "tab-scavenging-epic_free")
    page = _fire(app, SID_EPIC, activate=1, changed=f"{SID_EPIC}-activate.data")

    assert "Sin datos." in _json_text(page[f"{SID_EPIC}-results.children"]) and _json_prop(page[f"{SID_EPIC}-pager.children"], "hidden") is True


# ---------------------------------------------------------------------------
# ABTorrents: the feed of a private tracker, as its ETL writes it (T-135)
# ---------------------------------------------------------------------------

ABTORRENTS = "audiobooks_abtorrents"
SID_ABT = f"scavenging-search-{ABTORRENTS}"
TAB_ABT = f"tab-scavenging-{ABTORRENTS}"
ABTORRENTS_FEED = Path(__file__).resolve().parents[2] / "etl" / "fixtures" / "abtorrents_feed.xml"  # invented entries, a row of zeros as the passkey
ABTORRENTS_URL = "https://abtorrents.example/rss.php?cat=14&passkey=" + "0" * 32


def _abtorrents_records(body: bytes) -> list[dict]:
    """What the ETL makes of a feed body: the records it would write, built here without a request."""
    import feedparser

    from src.etl.goldigging import abtorrents_etl

    return abtorrents_etl.build_records(feedparser.parse(body), ABTORRENTS_URL)


def _big_feed(count: int) -> bytes:
    """A feed of ``count`` invented torrents, an hour apart, the last one the newest."""
    from datetime import datetime, timedelta
    from email.utils import format_datetime

    items = "".join(
        f'<item><title>Author - Book {n:03d} (2020) [MP3 - 64 kbps]</title><link>https://abtorrents.example/torrents.php?id={5000 + n}</link>'
        f'<pubDate>{format_datetime(datetime(2026, 11, 1) + timedelta(hours=n))}</pubDate>'
        f'<enclosure url="https://abtorrents.example/d/{n}.torrent" length="{1048576 * (n + 1)}" type="application/x-bittorrent"/></item>'
        for n in range(count)
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>ABTorrents</title><link>https://abtorrents.example/</link>{items}</channel></rss>'.encode()


def _abtorrents_path(root: Path) -> Path:
    return root / "goldigging_scavenging" / "output" / "abtorrents_rss_entries.json"


def test_the_abtorrents_subtab_sits_next_to_audiobooks_and_shows_the_torrents(tmp_path, monkeypatch):
    sources = [_real_source("audible", tmp_path / "audible" / "output" / "audible_releases_latest.json"), _real_source("audiobooks", tmp_path / "goldigging_scavenging" / "output" / "audiobooks_rss_entries.json")]
    for source, records in zip(sources, (_records(5), _records(5, "Audiobook")), strict=True):
        _write(Path(source["paths"][0]), records)
    _write(_abtorrents_path(tmp_path), _abtorrents_records(ABTORRENTS_FEED.read_bytes()))
    sources.append(_real_source(ABTORRENTS, _abtorrents_path(tmp_path)))
    monkeypatch.setattr(tab, "SCAVENGING_SOURCES", sources)
    app = _app()

    bar = _by_id(tab.render_scavenging_tab(), TAB_BAR)[0]
    assert [subtab.label for subtab in bar.children] == ["Audible", "Audiobooks", "ABTorrents"]  # right after «Audiobooks», as the bar sorts by key
    assert bar.active_tab == "tab-scavenging-audible"  # and the subtab in view is still the first of the bar

    _open(app, TAB_ABT)
    page = _fire(app, SID_ABT, activate=1, changed=f"{SID_ABT}-activate.data")
    results = page[f"{SID_ABT}-results.children"]
    shown = _json_text(results)
    assert _json_rows(results) == 4
    assert "Author One - Novel One (2019) [MP3 - 64 kbps] - Narrator A" in shown and "Tamaño: 412,4 MB" in shown
    assert "Joseph Conrad - El corazón de las tinieblas (1899) [M4B - 128 kbps]" in shown and "Tamaño: 7,0 GB · Unabridged, read in Spanish. Details" in shown
    assert "2026-11-30 09:12 UTC" in shown and "2026-11-29 02:40 UTC" in shown  # the Fecha column, as the tab shows every date
    assert "Fuente: ABTorrents" in shown and "Fuente: abtorrents" not in shown and "ABTORRENTS" in shown  # the source by its name (its key is ``abtorrents``), and the category as the type badge
    for header in ("Título / Recurso", "Detalles", "Precio/Tipo", "Fecha"):
        assert header in shown  # the table of its siblings
    serialized = json.dumps(page)
    assert "0" * 32 not in serialized and "passkey=<passkey>" in serialized  # the links go to the page without the key


def test_the_abtorrents_subtab_pages_and_searches_like_its_siblings(tmp_path, monkeypatch):
    # Regression with it: the shared loader tells records apart by their link without ?…, so a feed whose links differ
    # only by ``?id=`` showed one torrent. The source is read without that step (see test_scavenging_sources.py).
    _write(_abtorrents_path(tmp_path), _abtorrents_records(_big_feed(120)))
    monkeypatch.setattr(tab, "SCAVENGING_SOURCES", [_real_source(ABTORRENTS, _abtorrents_path(tmp_path))])
    app = _app()
    _open(app, TAB_ABT)

    first = _fire(app, SID_ABT, activate=1, changed=f"{SID_ABT}-activate.data")
    assert _json_rows(first[f"{SID_ABT}-results.children"]) == tab.MAX_ITEMS_PER_TAB
    assert "Book 119" in _json_text(first[f"{SID_ABT}-results.children"]) and "Book 019" not in _json_text(first[f"{SID_ABT}-results.children"])  # newest first
    assert _json_text(first[f"{SID_ABT}-pager.children"]) == "« Anterior Mostrando 100 de 120 · Página 1 de 2 Siguiente »"
    assert first[f"{SID_ABT}-page.data"] == 1

    second = _fire(app, SID_ABT, activate=1, page=1, clicks=(None, 1), changed=f"{SID_ABT}-next.n_clicks")
    assert _json_rows(second[f"{SID_ABT}-results.children"]) == 20 and "Book 000" in _json_text(second[f"{SID_ABT}-results.children"])
    assert second[f"{SID_ABT}-page.data"] == 2
    assert _json_text(second[f"{SID_ABT}-pager.children"]) == "« Anterior Mostrando 20 de 120 · Página 2 de 2 Siguiente »"

    # A search starts over on the first page: Book 110 to Book 119 (Book 011 does not contain "Book 11").
    found = _fire(app, SID_ABT, term="Book 11", activate=1, page=2, clicks=(1, 1), changed=f"{SID_ABT}.value")
    assert found[f"{SID_ABT}-page.data"] == 1
    assert _json_rows(found[f"{SID_ABT}-results.children"]) == 10
    assert "⛏️ 10 resultados para «Book 11»" in _json_text(found[f"{SID_ABT}-results.children"])
    assert _json_prop(found[f"{SID_ABT}-pager.children"], "hidden") is True


def test_the_abtorrents_subtab_is_absent_without_a_file_and_says_sin_datos_on_an_empty_one(tmp_path, monkeypatch):
    """Without the variable the ETL skips and writes nothing: then there is no subtab, as for any source without a file."""
    audible = tmp_path / "audible" / "output" / "audible_releases_latest.json"
    _write(audible, _records(5))
    monkeypatch.setattr(tab, "SCAVENGING_SOURCES", [_real_source(ABTORRENTS, _abtorrents_path(tmp_path)), _real_source("audible", audible)])

    assert SID_ABT not in _ids(tab.render_scavenging_tab()) and [subtab.label for subtab in _by_id(tab.render_scavenging_tab(), TAB_BAR)[0].children] == ["Audible"]

    _write(_abtorrents_path(tmp_path), [])
    app = _app()
    assert [subtab.label for subtab in _by_id(tab.render_scavenging_tab(), TAB_BAR)[0].children] == ["Audible", "ABTorrents"]
    _open(app, TAB_ABT)
    page = _fire(app, SID_ABT, activate=1, changed=f"{SID_ABT}-activate.data")

    assert "Sin datos." in _json_text(page[f"{SID_ABT}-results.children"]) and _json_prop(page[f"{SID_ABT}-pager.children"], "hidden") is True


# ---------------------------------------------------------------------------
# Uneed: the launches of uneed.best, as its ETL writes them (T-362)
# ---------------------------------------------------------------------------

UNEED = "uneed"
SID_UNEED = f"scavenging-search-{UNEED}"
TAB_UNEED = f"tab-scavenging-{UNEED}"


def _uneed_records(products: list[tuple[str, str, str]]) -> list[dict]:
    """What the ETL makes of a page: the records it would write for ``products`` (name, address, description), built by its own ``process_data`` without a request."""
    from src.etl.news import news_get_uneed

    return news_get_uneed.process_data([{"name": name, "url": url, "description": description, "source": "uneed.best"} for name, url, description in products])


def _read_at(record: dict) -> str:
    """The minute of the run a record is dated with ("created_at"), as the Fecha column prints it."""
    from datetime import datetime

    return datetime.fromisoformat(record["created_at"]).strftime("%Y-%m-%d %H:%M UTC")


def test_the_uneed_subtab_shows_the_launches_as_they_were_read(tmp_path, monkeypatch):
    """T-362. The ETL had written since February 2026 with nothing reading it. Over the records of its own ``process_data``: opened, the subtab builds
    its rows. The name links to the page of the tool on uneed.best, the tagline is the summary, the source reads «Uneed», the badge says LAUNCH
    and the date column the minute of the run. The topics are not printed (the badge is the type); a search is what reads them."""
    written = _uneed_records([("Notely", "https://www.uneed.best/tool/0", "Notes that sort themselves"), ("Boardly", "https://www.uneed.best/tool/1", "Feedback boards for product teams")])
    path = tmp_path / "uneed" / "uneed_latest.json"
    _write(path, written)
    monkeypatch.setattr(tab, "SCAVENGING_SOURCES", [_real_source(UNEED, path)])
    app = _app()

    bar = _by_id(tab.render_scavenging_tab(), TAB_BAR)[0]
    assert [subtab.label for subtab in bar.children] == ["Uneed"]  # the real entry, its label and its adapter

    _open(app, TAB_UNEED)
    page = _fire(app, SID_UNEED, activate=1, changed=f"{SID_UNEED}-activate.data")
    results = page[f"{SID_UNEED}-results.children"]
    shown = _json_text(results)
    assert _json_rows(results) == 2
    assert "Notely" in shown and "Boardly" in shown and shown.count("Fuente: Uneed") == 2
    assert shown.count("LAUNCH") == 2 and shown.count(_read_at(written[0])) == 2  # "created_at": the time of the run, as the tab prints every date
    assert "Notes that sort themselves" in shown and "Feedback boards for product teams" in shown
    assert [node["props"].get("href") for node in _json_all(results) if node.get("type") == "A"] == ["https://www.uneed.best/tool/0", "https://www.uneed.best/tool/1"]
    serialized = json.dumps(results)
    assert "uneed_product_" not in serialized and "uneed_scrape_playwright" not in serialized and "votes_count" not in serialized  # the fields of the file that no row shows

    assert "tools" not in shown and '"tech, tools"' not in serialized  # the topics are in the file (the same two for every record), never on the row
    found = _fire(app, SID_UNEED, term="tools", activate=1, page=1, changed=f"{SID_UNEED}.value")
    assert "⛏️ 2 resultados para «tools»" in _json_text(found[f"{SID_UNEED}-results.children"]) and _json_rows(found[f"{SID_UNEED}-results.children"]) == 2  # a search is what reads them


def test_the_controllers_stay_idle_when_their_shells_arrive(root):
    # Everything the controller takes as an input is new at the same time as what it writes, so Dash shows it the
    # inserted components once: that is not a trigger, with or without the dispatcher having marked the subtab.
    app = _app()
    assert _fire(app, SID_A) == {}
    assert _fire(app, SID_A, activate=1) == {}


def test_stores_are_real_dcc_stores(root):
    stores = [node for node in _walk(tab.render_scavenging_tab()) if isinstance(node, dcc.Store)]

    # Courses has no subtab yet, but its activate store is there: the dispatcher writes it (see the test below).
    assert {store.id for store in stores} == {f"{SID_A}-page", f"{SID_A}-activate", f"{SID_B}-page", f"{SID_B}-activate", f"{SID_COURSES}-activate"}


def test_every_output_of_every_callback_that_can_run_is_in_the_layout(root):
    # Found in the browser, after every test here passed. Dash refuses to run a callback while any of its Outputs
    # is missing from the page, exactly as for an Input, and nothing says so outside the console. The dispatcher
    # lists the store of every live source, file or not: when only the rendered subtabs carried theirs, it never
    # ran where a source had no file, and no subtab was built on opening the tab.
    layout = tab.render_scavenging_tab()
    in_page = _ids(layout)
    app = _app(layout)

    assert all(component_id in in_page for component_id in _output_ids(_callback(app, "-activate.data")))
    # The controller of a source without a subtab has none of its controls in the page, so nothing can set it going.
    with_a_subtab = [cb for cb in app._callback_list if "-results.children" in cb["output"] and cb["inputs"][0]["id"] in in_page]
    assert len(with_a_subtab) == 2
    for cb in with_a_subtab:
        assert all(component_id in in_page for component_id in _output_ids(cb)), cb["output"]
