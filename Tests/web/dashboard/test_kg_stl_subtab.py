"""The "Impresión 3D" subtab of Knowledge Garden (T-152).

The subtab follows the pattern of the others (lazy table, one controller,
``prevent_initial_call=True``) and has two buttons in front of its search box,
«Populares» and «Nuevos», each showing one listing of each site (Printables
and MakerWorld) as one table. A row shows what a model carries: its rank, the
counts the site publishes, its author, its publication date and its summary.
The callbacks are driven through Dash's real endpoint, as the browser would.
Fixture-based: the data loader and the saved-items file are replaced, so
nothing reads ``data/`` and nothing touches the network.

The records here have the shape ``src/etl/stl/`` stores (``StlModel``).
"""

from pathlib import Path

import dash
import pytest

from src.etl.stl import makerworld_etl, printables_etl
from src.services.data_loader import KNOWLEDGE_SOURCES_CONFIG
from src.web.dashboard.components import knowledge_garden_tab as tab
from src.web.dashboard.components import saved_items
from src.web.dashboard.components.saved_items import SAVE_CANDIDATES

SEARCH = "knowledge-search-printables_popular-makerworld_popular"
SUBTAB = "knowledge-tab-stl"
LISTS = {"Populares": ["printables_popular", "makerworld_popular"], "Nuevos": ["printables_newest", "makerworld_newest"]}
STORE = f"{SEARCH}-list"
BUTTONS = {"Populares": f"{SEARCH}-list-Populares", "Nuevos": f"{SEARCH}-list-Nuevos"}
SNAPSHOT = "2026-12-01T06:00:00Z"

# What the ETLs store, per model:
# title, rank, likes, makes, downloads, remixes, collections, author, summary, publication date, first sighting, tags.
PRINTABLES_POPULAR = [
    ("Honeycomb storage wall", 1, 62892, 2548, 287671, 3174, 31068, "RostaP", "Wall for attaching hooks and holders for your tools.", "2023-08-12T17:12:11Z", "2026-11-20T06:00:00Z", ["honeycomb", "wall"]),
    ("3D BENCHY", 2, 23026, 9146, 606582, 837, 8595, "Prusa Research", "Author: CreativeTools 3DBenchy is a 3D model specifically designed for testing and benchmarking 3D printers.", "2025-02-14T09:26:10Z", "2026-11-20T06:00:00Z", ["benchy", "calibration"]),
    ("Rugged Box (Parametric)", 4, 36901, 1492, 172829, 1065, 17276, "Whity", "Fully parameterized rugged tool box", "2026-07-22T18:39:01Z", SNAPSHOT, ["box", "parametric"]),
]
MAKERWORLD_POPULAR = [
    ("Mini Rotatable Skadis Organizer", 1, 782, 343, 1048, None, 2843, "Kong 3D", "Mini Rotatable Skadis Organizer Same spin, less desk space.", "2026-11-25T03:17:21Z", "2026-11-22T06:00:00Z", ["skadis", "ikea"]),
]
PRINTABLES_NEWEST = [("Protective grille for a bicycle speaker.", 1, 0, 0, 0, 0, 0, "MaxPi", "Protective grille for a bicycle speaker from AliExpress.", "2026-12-01T02:34:04Z", SNAPSHOT, ["bicycle"])]
MAKERWORLD_NEWEST = [("FORTNITE save the world husk", 1, 0, 0, 0, None, 0, "RIFT", "", "2026-12-01T02:30:27Z", SNAPSHOT, [])]
META = {
    "Honeycomb storage wall": "#1 · 62,892 me gusta · 2,548 impresiones · 287,671 descargas · 3,174 remixes · 31,068 colecciones",
    "Mini Rotatable Skadis Organizer": "#1 · 782 me gusta · 343 impresiones · 1,048 descargas · 2,843 colecciones",
    "Protective grille for a bicycle speaker.": "#1 · 0 me gusta · 0 impresiones · 0 descargas · 0 remixes · 0 colecciones",
}
BY = {"Honeycomb storage wall": "de RostaP · publicado el 2023-08-12", "Mini Rotatable Skadis Organizer": "de Kong 3D · publicado el 2026-11-25"}
# Newest sighting first; among equals, the order of the files, Printables before MakerWorld.
POPULAR_ORDER = ["Rugged Box (Parametric)", "Mini Rotatable Skadis Organizer", "Honeycomb storage wall", "3D BENCHY"]
POPULAR_DATES = ["2026-12-01T06:00:00+00:00", "2026-11-22T06:00:00+00:00", "2026-11-20T06:00:00+00:00", "2026-11-20T06:00:00+00:00"]


def _record(site: str, listing: str, model: tuple) -> dict:
    """One stored record, with every field the ETL writes."""
    title, rank, likes, makes, downloads, remixes, collections, author, summary, published, first_seen, tags = model
    slug = title.lower().replace(" ", "-")
    host = "https://www.printables.com/model" if site == "printables" else "https://makerworld.com/en/models"
    return {
        "source": "Printables" if site == "printables" else "MakerWorld",
        "site": site,
        "listing": listing,
        "title": title,
        "url": f"{host}/{rank}-{slug}",
        "summary": summary,
        "author": author,
        "author_handle": author.lower().replace(" ", ""),
        "likes_count": likes,
        "downloads_count": downloads,
        "makes_count": makes,
        "remixes_count": remixes,
        "collections_count": collections,
        "rank": rank,
        "license": "Creative Commons — Attribution",
        "tags": list(tags),
        "model_published_at": published,
        "model_id": str(rank),
        "snapshot_at": SNAPSHOT,
        "first_seen": first_seen,
        "content_type": "stl_model",
    }


def _data() -> dict:
    """What every configured source holds: the four files of the two sites."""
    return {
        "printables_popular": [_record("printables", "popular", model) for model in PRINTABLES_POPULAR],
        "makerworld_popular": [_record("makerworld", "popular", model) for model in MAKERWORLD_POPULAR],
        "printables_newest": [_record("printables", "newest", model) for model in PRINTABLES_NEWEST],
        "makerworld_newest": [_record("makerworld", "newest", model) for model in MAKERWORLD_NEWEST],
    }


@pytest.fixture
def saved_file(tmp_path, monkeypatch):
    """A temp file as the saved-items store: the stars never touch the real one."""
    fake = tmp_path / "saved_items.json"
    monkeypatch.setattr(saved_items, "SAVED_FILE", fake)
    monkeypatch.setattr(saved_items, "_saved_stamp", None)
    SAVE_CANDIDATES.clear()
    yield fake
    SAVE_CANDIDATES.clear()


@pytest.fixture
def app(saved_file, monkeypatch):
    """The Knowledge Garden app over fixture data."""
    monkeypatch.setattr(tab, "get_all_knowledge_data", lambda force_refresh=False: _data())
    application = dash.Dash("test-kg-stl")
    tab.register_knowledge_garden_callbacks(application)
    application.layout = tab.render_knowledge_garden_tab()
    return application


# --- Trees as Dash serializes them: dictionaries, lists and strings ---


def _json(component):
    """A component tree as dictionaries, lists and plain values (what the endpoint answers)."""
    if hasattr(component, "to_plotly_json"):
        component = component.to_plotly_json()
    if isinstance(component, dict):
        return {key: _json(value) for key, value in component.items()}
    if isinstance(component, (list, tuple)):
        return [_json(item) for item in component]
    return component


def _components(node, kind: str | None = None) -> list[dict]:
    """Every serialized component of a type, in document order."""
    return [item for item in _components_of(node) if kind is None or item.get("type") == kind]


def _components_of(node):
    if isinstance(node, dict):
        if "type" in node and "props" in node:
            yield node
        for value in node.values():
            yield from _components_of(value)
    elif isinstance(node, list):
        for child in node:
            yield from _components_of(child)


def _visible(node) -> list[str]:
    """The strings a tree shows (component children), in document order."""
    if isinstance(node, dict) and "props" in node:
        return _visible(node["props"].get("children"))
    if isinstance(node, list):
        return [text for child in node for text in _visible(child)]
    return [node] if isinstance(node, str) else []


def _text(component) -> str:
    return " ".join(_visible(_json(component)))


def _squeeze(text: str) -> str:
    """``text`` without whitespace: a highlighted title comes as one string per fragment of it."""
    return "".join(text.split())


def _links(component) -> list[dict]:
    return _components(component, "A")


def _ids(component) -> set:
    return {item["props"]["id"] for item in _components(component) if "id" in item["props"]}


def _with(component, attribute: str) -> list[dict]:
    """Every component that carries a ``data-*`` attribute (set after construction by the tab)."""
    return [item for item in _components(component) if attribute in item["props"]]


def _rows(component) -> list[dict]:
    """Table rows that carry a NUEVO date, in order."""
    return [item for item in _components(component, "Tr") if "data-kg-date" in item["props"]]


def _cards(component) -> list[dict]:
    """Card wrappers: the ``Div`` of each card carries the NUEVO date."""
    return [item for item in _components(component, "Div") if "data-kg-date" in item["props"]]


def _names(component) -> list[str]:
    """The title of every row or card, in order: the first link of each."""
    return [_text(_links(item)[0]) for item in (_rows(component) or _cards(component))]


def _callback(app, marker: str) -> dict:
    """The callback whose output spec contains ``marker``, as the app lists it for the renderer."""
    return next(entry for entry in app._callback_list if marker in entry["output"])


def _controller(app) -> dict:
    """The server controller of the subtab: the callback that writes its results and takes its search box as an input.

    (The integration branch adds a clientside listener on the same output; this one is told apart by its inputs.)
    """
    return next(entry for entry in app._callback_list if f"{SEARCH}-results.children" in entry["output"] and any(spec["id"] == SEARCH for spec in entry["inputs"]))


def _post(app, entry, values: dict, changed, states: dict | None = None) -> dict:
    """POST the callback as the browser would and return what it changed.

    ``values`` and ``states`` map ``id.property`` to the value sent; a slot
    left out is sent as ``None``. ``changed`` are the ``id.prop`` keys the
    renderer reports. Outputs the callback left alone are not in the answer.
    """
    if entry["output"].startswith(".."):
        outputs = [dict(zip(("id", "property"), part.rsplit(".", 1), strict=True)) for part in entry["output"][2:-2].split("...")]
    else:
        outputs = dict(zip(("id", "property"), entry["output"].rsplit(".", 1), strict=True))
    states = states or {}
    body = {
        "output": entry["output"],
        "outputs": outputs,
        "inputs": [{**spec, "value": values.get(f"{spec['id']}.{spec['property']}")} for spec in entry["inputs"]],
        "changedPropIds": list(changed),
        "state": [{**spec, "value": states.get(f"{spec['id']}.{spec['property']}")} for spec in entry["state"]],
    }
    response = app.server.test_client().post("/_dash-update-component", json=body)
    assert response.status_code == 200, response.get_data(as_text=True)[-800:]
    return response.get_json()["response"]


def _actuate(app, *, activate=None, search=None, clicks: str | None = None, view="list", page=None, on_screen="Populares", changed: str) -> dict:
    """Send one request to the subtab's controller. ``page`` is what the page store holds: empty until the table exists."""
    values = {f"{SEARCH}.value": search, f"{SEARCH}-activate.data": activate}
    if clicks:
        values[f"{SEARCH}-{clicks}.n_clicks"] = 1
    return _post(app, _controller(app), values, [changed], {f"{SEARCH}-page.data": page, f"{SEARCH}-view.data": view, f"{STORE}.data": on_screen})


def _pick(app, name: str, *, on_screen="Populares", view="list", page=1, search=None, clicks=1) -> dict:
    """Click a list button as the browser would while ``on_screen`` is the list shown; returns what changed."""
    return _post(app, _controller(app), {f"{SEARCH}.value": search, f"{BUTTONS[name]}.n_clicks": clicks}, [f"{BUTTONS[name]}.n_clicks"], {f"{SEARCH}-page.data": page, f"{SEARCH}-view.data": view, f"{STORE}.data": on_screen})


def _open(app, search: str | None = None) -> dict:
    """Open the subtab as the browser does: the dispatcher marks it, its controller builds the table."""
    dispatch = _callback(app, f"{SEARCH}-activate.data")

    marked = _post(app, dispatch, {f"{tab.KG_TABS_ID}.active_tab": SUBTAB}, [f"{tab.KG_TABS_ID}.active_tab"])

    assert marked == {f"{SEARCH}-activate": {"data": 1}}
    return _actuate(app, activate=1, search=search, changed=f"{SEARCH}-activate.data")


def _fills(on_screen: str) -> dict:
    """What the controller writes to the two buttons when ``on_screen`` is the list shown."""
    return {button: {"color": "primary" if name == on_screen else "secondary"} for name, button in BUTTONS.items()}


def _subtab(layout) -> dict:
    """The subtab's ``Tab`` as Dash serializes it."""
    (subtab,) = [item for item in _components(layout, "Tab") if item["props"].get("tab_id") == SUBTAB]
    return subtab


def _build(saved_file, monkeypatch, data: dict) -> dash.Dash:
    """A Knowledge Garden app over ``data``."""
    monkeypatch.setattr(tab, "get_all_knowledge_data", lambda force_refresh=False: data)
    application = dash.Dash("test-kg-stl-data")
    tab.register_knowledge_garden_callbacks(application)
    application.layout = tab.render_knowledge_garden_tab()
    return application


# --- The subtab and its wiring ---


def test_the_subtab_is_the_last_one_on_the_bar_after_xteink(app):
    labels = [definition["label"] for definition in tab.KNOWLEDGE_TAB_DEFINITIONS]

    assert labels[-2:] == ["XTeink", "Impresión 3D"]
    layout = _json(app.layout)
    subtab = _subtab(layout)
    assert subtab["props"]["label"] == "Impresión 3D"
    (box,) = [item for item in _components(layout) if item["props"].get("id") == SEARCH]
    assert box["props"]["placeholder"] == "Buscar en Impresión 3D…"
    assert box["props"]["debounce"] == tab.KG_SEARCH_DEBOUNCE_MS


def test_the_subtab_reads_the_files_the_etls_write():
    (definition,) = [definition for definition in tab.KNOWLEDGE_TAB_DEFINITIONS if definition["id"] == "stl"]

    # «Populares» is on screen when the subtab opens; «Nuevos» leads to the newest listing of each site.
    assert definition["keys"] == LISTS["Populares"] and definition["lists"] == LISTS
    for name, keys in LISTS.items():
        for key in keys:
            source = KNOWLEDGE_SOURCES_CONFIG[key]
            path = Path(source["path"])
            site, listing = key.split("_")
            assert path.parts[-3:] == ("data", "stl", f"{site}_{listing}_latest.json")
            assert (makerworld_etl if site == "makerworld" else printables_etl).latest_path(path.parent, listing) == path
            assert listing == ("popular" if name == "Populares" else "newest")
    # The subtab is the only way to those four files: one controller, two buttons, four sources.
    assert [definition["id"] for definition in tab.KNOWLEDGE_TAB_DEFINITIONS if "lists" in definition] == ["stl"]


def test_the_toolbar_opens_with_two_buttons_the_popular_one_filled(app):
    layout = _json(app.layout)
    subtab = _subtab(layout)
    (group,) = _components(subtab, "ButtonGroup")
    buttons = _components(group, "Button")

    assert [button["props"]["id"] for button in buttons] == list(BUTTONS.values())
    assert ["".join(_visible(button)) for button in buttons] == ["Populares", "Nuevos"]
    assert [button["props"]["color"] for button in buttons] == ["primary", "secondary"]
    assert all(button["props"]["n_clicks"] == 0 for button in buttons)
    # The group opens the row of the search box…
    toolbar = _components(subtab, "Row")[0]
    assert _components(toolbar["props"]["children"][0], "ButtonGroup") == [group]
    assert SEARCH in _ids(toolbar["props"]["children"][1])
    # …and the list on screen starts as «Populares», which a store holds.
    (store,) = [item for item in _components(subtab, "Store") if item["props"].get("id") == STORE]
    assert store["props"]["data"] == "Populares"
    # Every string of the toolbar is Spanish: the search box and the Refresh button of the shared bar included.
    texts = " ".join(_text(part) for part in toolbar["props"]["children"])
    assert "🔄 Actualizar" in texts and "Refresh" not in texts and "Filter" not in texts
    assert "▦ Tarjetas" in texts
    # The list buttons are the only ones besides Trendshift's period selector: one group each.
    assert len(_components(layout, "ButtonGroup")) == 2


def test_the_table_is_not_built_until_the_subtab_is_opened(app):
    (results,) = [item for item in _components(_json(app.layout)) if item["props"].get("id") == f"{SEARCH}-results"]

    assert _rows(results) == []
    assert _text(results) == ""  # empty until its controller fills it: the spinner of the zone says the rest (T-521)
    # The counter of new items reads the first sightings, not the snapshot: the snapshot changes every cycle.
    (pending,) = _with(results, "data-kg-dates")
    assert pending["props"]["data-kg-dates"].split(",") == POPULAR_DATES


def test_one_controller_is_wired_and_idle_on_insertion(app):
    controller = _controller(app)

    assert controller["prevent_initial_call"] is True
    assert [spec["id"] for spec in controller["inputs"]] == [SEARCH, f"{SEARCH}-prev", f"{SEARCH}-next", f"{SEARCH}-refresh", f"{SEARCH}-view-toggle", f"{SEARCH}-activate", *BUTTONS.values()]
    assert [spec["id"] for spec in controller["state"]] == [f"{SEARCH}-page", f"{SEARCH}-view", STORE]
    assert {spec["id"] for spec in controller["inputs"] + controller["state"]} <= _ids(_json(app.layout))
    # One callback writes every output of the subtab, the list store and the fill of each button included.
    for output in (f"{SEARCH}-page.data", f"{SEARCH}-view.data", f"{SEARCH}-view-toggle.children", f"{SEARCH}-page-info.children", f"{SEARCH}-prev.disabled", f"{SEARCH}-next.disabled", f"{STORE}.data", *(f"{button}.color" for button in BUTTONS.values())):
        assert sum(1 for entry in app._callback_list if output in entry["output"]) == 1
    (dispatcher,) = [entry for entry in app._callback_list if f"{SEARCH}-activate.data" in entry["output"]]
    assert [spec["id"] for spec in dispatcher["inputs"]] == [tab.KG_TABS_ID]
    (clear,) = [entry for entry in app._callback_list if any(spec["id"] == f"{SEARCH}-clear" and spec["property"] == "n_clicks" for spec in entry["inputs"])]
    assert f"{SEARCH}.value" in clear["output"] and clear["prevent_initial_call"] is True
    assert _actuate(app, activate=0, changed=f"{SEARCH}-activate.data") == {}


def test_another_subtab_does_not_reach_the_controller(app):
    dispatch = _callback(app, f"{SEARCH}-activate.data")

    answer = _post(app, dispatch, {f"{tab.KG_TABS_ID}.active_tab": "knowledge-tab-lesswrong"}, [f"{tab.KG_TABS_ID}.active_tab"])

    assert f"{SEARCH}-activate" not in answer
    assert _actuate(app, activate=0, changed=f"{SEARCH}-activate.data") == {}


def test_every_list_source_is_covered_by_the_global_search_and_the_health_dots():
    assert set(LISTS["Populares"]) | set(LISTS["Nuevos"]) <= tab._subtab_source_keys()


# --- Rows: what a model carries ---


def test_opening_the_subtab_builds_the_popular_lists_of_both_sites(app):
    answer = _open(app)

    assert _names(answer[f"{SEARCH}-results"]["children"]) == POPULAR_ORDER
    rows = _rows(answer[f"{SEARCH}-results"]["children"])
    assert "de Whity · publicado el 2026-07-22" in _text(rows[0])
    assert _squeeze(META["Mini Rotatable Skadis Organizer"]) in _squeeze(_text(rows[1])) and BY["Mini Rotatable Skadis Organizer"] in _text(rows[1])
    assert "Same spin, less desk space." in _text(rows[1])
    assert _squeeze(META["Honeycomb storage wall"]) in _squeeze(_text(rows[2])) and BY["Honeycomb storage wall"] in _text(rows[2])
    # The site is its own column; the Date column is the first sighting, as in every subtab.
    assert [[cell for cell in _visible(row) if cell in ("Printables", "MakerWorld")] for row in rows] == [["Printables"], ["MakerWorld"], ["Printables"], ["Printables"]]
    assert "2026-12-01 06:00 UTC" in _text(rows[0])
    # The table headers are Spanish.
    assert [text for text in _visible(answer[f"{SEARCH}-results"]["children"]) if text in ("Título", "Sitio", "Fecha")] == ["Título", "Sitio", "Fecha"]
    assert "Title" not in _visible(answer[f"{SEARCH}-results"]["children"])
    assert answer[f"{SEARCH}-page-info"]["children"] == "Mostrando 4 de 4 · Página 1 de 1"
    assert answer[f"{SEARCH}-prev"] == {"disabled": True} and answer[f"{SEARCH}-next"] == {"disabled": True}
    assert answer[STORE] == {"data": "Populares"}
    assert {button: answer[button] for button in BUTTONS.values()} == _fills("Populares")


def test_each_row_links_its_model_and_offers_the_garden_star(app):
    answer = _open(app)

    rows = _rows(answer[f"{SEARCH}-results"]["children"])
    links = [_links(row)[0] for row in rows]
    assert [link["props"]["href"] for link in links] == ["https://www.printables.com/model/4-rugged-box-(parametric)", "https://makerworld.com/en/models/1-mini-rotatable-skadis-organizer", "https://www.printables.com/model/1-honeycomb-storage-wall", "https://www.printables.com/model/2-3d-benchy"]
    assert all(link["props"]["target"] == "_blank" for link in links)
    # The star is a plain button in the first cell, as in every subtab: the badge of a newcomer goes on the title.
    (star,) = _with(rows[0], "data-kg-hash")
    assert star["type"] == "Button" and star["props"]["data-kg-saved"] == "0"
    assert "☆" in _text(rows[0])
    candidate = SAVE_CANDIDATES[star["props"]["data-kg-hash"]]
    assert candidate["title"] == "Rugged Box (Parametric)" and candidate["tab"] == "knowledge_garden"


def test_every_row_carries_its_nuevo_date(app):
    answer = _open(app)

    rows = _rows(answer[f"{SEARCH}-results"]["children"])
    assert [row["props"]["data-kg-date"] for row in rows] == POPULAR_DATES


def test_a_model_without_counts_shows_what_it_has(app):
    """MakerWorld publishes no remix count: the line follows the record."""
    answer = _open(app)

    rows = _rows(answer[f"{SEARCH}-results"]["children"])
    assert _squeeze(META["Mini Rotatable Skadis Organizer"]) in _squeeze(_text(rows[1]))
    assert "remixes" not in _text(rows[1])


def test_clicking_nuevos_rebuilds_the_rows_from_the_newest_lists(app):
    _open(app)

    answer = _pick(app, "Nuevos")

    assert answer[STORE] == {"data": "Nuevos"}
    assert answer[f"{SEARCH}-page"] == {"data": 1}
    assert _names(answer[f"{SEARCH}-results"]["children"]) == ["Protective grille for a bicycle speaker.", "FORTNITE save the world husk"]
    rows = _rows(answer[f"{SEARCH}-results"]["children"])
    assert _squeeze(META["Protective grille for a bicycle speaker."]) in _squeeze(_text(rows[0]))
    # A model without a summary keeps the row short: nothing stands in for it.
    assert "de RIFT · publicado el 2026-12-01" in _text(rows[1]) and "AliExpress" not in _text(rows[1])
    assert answer[f"{SEARCH}-page-info"]["children"] == "Mostrando 2 de 2 · Página 1 de 1"
    assert {button: answer[button] for button in BUTTONS.values()} == _fills("Nuevos")

    answer = _pick(app, "Populares", on_screen="Nuevos")

    assert answer[STORE] == {"data": "Populares"}
    assert _names(answer[f"{SEARCH}-results"]["children"]) == POPULAR_ORDER


def test_clicking_the_button_on_screen_changes_nothing(app):
    """The rows on screen are the right ones already: not one output moves."""
    _open(app)

    assert _pick(app, "Populares") == {}


def test_a_button_dash_inserted_changes_nothing(app):
    """Dash shows the callback a button it inserted or rendered again, with no click: not one output moves."""
    _open(app)
    inserted = _post(app, _controller(app), {f"{BUTTONS['Nuevos']}.n_clicks": None}, [f"{BUTTONS['Nuevos']}.n_clicks"], {f"{SEARCH}-page.data": 1, f"{SEARCH}-view.data": "list", f"{STORE}.data": "Populares"})

    assert inserted == {}


def test_the_search_filters_and_highlights(app):
    _open(app)

    answer = _actuate(app, search="benchy", page=1, changed=f"{SEARCH}.value")

    assert [_squeeze(name) for name in _names(answer[f"{SEARCH}-results"]["children"])] == ["3DBENCHY"]
    (row,) = _rows(answer[f"{SEARCH}-results"]["children"])
    marks = [mark["props"]["children"] for mark in _components(row, "Mark")]
    assert marks[0] == "BENCHY" and all("benchy" in mark.lower() for mark in marks)
    assert "🌱 1 resultado para «benchy»" in _text(answer[f"{SEARCH}-results"]["children"])
    assert answer[f"{SEARCH}-page"] == {"data": 1}


def test_the_search_reads_the_author_the_tags_and_the_site(app):
    _open(app)

    assert _names(_actuate(app, search="kong", page=1, changed=f"{SEARCH}.value")[f"{SEARCH}-results"]["children"]) == ["Mini Rotatable Skadis Organizer"]
    assert _names(_actuate(app, search="ikea", page=1, changed=f"{SEARCH}.value")[f"{SEARCH}-results"]["children"]) == ["Mini Rotatable Skadis Organizer"]
    assert _names(_actuate(app, search="makerworld", page=1, changed=f"{SEARCH}.value")[f"{SEARCH}-results"]["children"]) == ["Mini Rotatable Skadis Organizer"]
    assert _names(_actuate(app, search="calibration", page=1, changed=f"{SEARCH}.value")[f"{SEARCH}-results"]["children"]) == ["3D BENCHY"]


def test_a_search_without_matches_says_so_in_spanish(app):
    _open(app)

    answer = _actuate(app, search="zzz", page=1, changed=f"{SEARCH}.value")

    assert _text(answer[f"{SEARCH}-results"]["children"]) == "Sin resultados para «zzz»."
    assert answer[f"{SEARCH}-page-info"]["children"] == "Sin datos."
    assert answer[f"{SEARCH}-prev"] == {"disabled": True}


def test_an_empty_listing_says_so_in_spanish(saved_file, monkeypatch):
    application = _build(saved_file, monkeypatch, {"printables_popular": [], "makerworld_popular": [], "printables_newest": [], "makerworld_newest": []})

    answer = _open(application)

    assert _text(answer[f"{SEARCH}-results"]["children"]) == "Sin datos."
    assert answer[f"{SEARCH}-page-info"]["children"] == "Sin datos."
    assert _pick(application, "Nuevos")[f"{SEARCH}-page-info"]["children"] == "Sin datos."


def test_the_view_toggle_and_refresh_keep_the_list_on_screen(app):
    _open(app)
    _pick(app, "Nuevos")

    answer = _actuate(app, clicks="view-toggle", page=1, on_screen="Nuevos", changed=f"{SEARCH}-view-toggle.n_clicks")

    assert answer[f"{SEARCH}-view"] == {"data": "cards"}
    assert answer[f"{SEARCH}-view-toggle"] == {"children": "☰ Lista"}
    cards = _cards(answer[f"{SEARCH}-results"]["children"])
    assert _names(answer[f"{SEARCH}-results"]["children"]) == ["Protective grille for a bicycle speaker.", "FORTNITE save the world husk"]
    assert "Printables" in _visible(cards[0]) and "MakerWorld" in _visible(cards[1])
    assert _squeeze(META["Protective grille for a bicycle speaker."]) in _squeeze(_text(cards[0]))
    assert "de MaxPi · publicado el 2026-12-01" in _text(cards[0])
    assert "speaker from AliExpress." in _text(cards[0])
    assert "2026-12-01 06:00 UTC" in _text(cards[0])
    (star,) = _with(cards[0], "data-kg-hash")
    assert star["type"] == "Button"
    assert answer[STORE] == {"data": "Nuevos"}
    assert {button: answer[button] for button in BUTTONS.values()} == _fills("Nuevos")

    # Refresh keeps the list and the view too.
    answer = _actuate(app, clicks="refresh", page=1, view="cards", on_screen="Nuevos", changed=f"{SEARCH}-refresh.n_clicks")
    assert answer[STORE] == {"data": "Nuevos"} and _names(answer[f"{SEARCH}-results"]["children"]) == ["Protective grille for a bicycle speaker.", "FORTNITE save the world husk"]
    assert answer[f"{SEARCH}-view"] == {"data": "cards"}

    # The other listing, from the cards: the cards stay.
    answer = _pick(app, "Populares", on_screen="Nuevos", view="cards")
    assert _names(answer[f"{SEARCH}-results"]["children"]) == POPULAR_ORDER and answer[f"{SEARCH}-view"] == {"data": "cards"}


def test_refresh_reads_the_files_again(app, monkeypatch):
    """The controller forces the reload before it builds; the table then reads what that reload left in the cache."""
    _open(app)
    fresh = []
    monkeypatch.setattr(tab, "get_all_knowledge_data", lambda force_refresh=False: fresh.append(force_refresh) or _data())

    _actuate(app, clicks="refresh", page=1, changed=f"{SEARCH}-refresh.n_clicks")

    assert fresh and fresh[0] is True


def test_the_clear_button_empties_the_search_box(app):
    clear = next(entry for entry in app._callback_list if any(spec["id"] == f"{SEARCH}-clear" and spec["property"] == "n_clicks" for spec in entry["inputs"]))

    assert _post(app, clear, {f"{SEARCH}-clear.n_clicks": 1}, [f"{SEARCH}-clear.n_clicks"]) == {SEARCH: {"value": ""}}


def test_a_controller_error_is_said_in_spanish(app, monkeypatch):
    _open(app)

    def broken(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(tab, "_kg_stl_view", broken)
    answer = _actuate(app, search="x", page=1, changed=f"{SEARCH}.value")

    assert "Error al buscar: RuntimeError: disk full" in _text(answer[f"{SEARCH}-results"]["children"])  # the type and, for a local error, the message (T-410)
    assert answer[f"{SEARCH}-page"] == {"data": 1} and answer[f"{SEARCH}-prev"] == {"disabled": True}
    assert not set(BUTTONS.values()) & set(answer)  # the listing on screen is not touched by an error


# --- The Trendshift subtab keeps its own mechanism ---


def test_the_period_selector_of_trendshift_is_untouched(app):
    layout = _json(app.layout)

    periods = [item for item in _components(layout, "Store") if str(item["props"].get("id", "")).endswith("-period")]
    lists = [item for item in _components(layout, "Store") if str(item["props"].get("id", "")).endswith("-list")]
    assert [store["props"]["id"] for store in periods] == ["knowledge-search-trendshift-period"]
    assert [store["props"]["id"] for store in lists] == [STORE]
