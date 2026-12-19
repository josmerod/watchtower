"""The Feeds tab (T-131): Hacker News, Indie Hackers, Medium, the Kagi feeds and Podcasts in one tab, built one subtab at a time.

The tab follows the Scavenging pattern (T-170): the layout holds a shell per feed, a dispatcher on the subtab bar marks the subtab opened and only its
controller builds a page. The callbacks are called the way the browser calls them, POST /_dash-update-component on a Dash app through Flask's test
client, so what ``dash.ctx`` holds is Dash's own and not a mock.
Fixtures only: the feed files live under tmp_path and the saved-items store is a temp file; nothing under data/ is read or written.
"""

import csv
import io
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import dash
import dash_bootstrap_components as dbc
import pytest
from dash import html

import src.web.dashboard.components.feeds_tab as tab
from src.services import data_loader
from src.web.dashboard.components import knowledge_garden_tab as garden
from src.web.dashboard.components import news_tab, saved_items

HN, KAGI, POD = "hackernews", "kagi_science", "podcasts"
SID_HN, SID_KAGI, SID_POD = "feeds-search-hackernews", "feeds-search-kagi_science", "feeds-search-podcasts"
TAB_BAR = "feeds-source-tabs-main"
REPO_ROOT = Path(__file__).resolve().parents[3]
JS = REPO_ROOT / "src" / "web" / "dashboard" / "assets" / "js"
TOOLBAR_CLASSES = {"wt-mark-all-read", "wt-toggle-hide-read", "wt-read-count"}

# Relative to the clock, not a fixed day: the callbacks compare with datetime.now(), and a fixed date rots (T-215).
NOW = datetime.now(timezone.utc).replace(microsecond=0)


# ---------------------------------------------------------------------------
# Fixtures and small readers of component trees
# ---------------------------------------------------------------------------


def _records(count: int, key: str, prefix: str = "Item", start_hours_ago: int = 1) -> list[dict]:
    """``count`` records of feed ``key``: the highest index is the newest, ``start_hours_ago`` old, and every other one an hour older."""
    return [
        {
            "title": f"{prefix} {n:03d}",
            "url": f"https://example.com/{prefix}/{n:03d}",
            "source": key,
            "published_at": (NOW - timedelta(hours=start_hours_ago + count - 1 - n)).isoformat(),
        }
        for n in range(count)
    ]


def _write(path: Path, payload) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def _config(key: str, path: Path, name: str) -> dict:
    return {"path": str(path), "name": name}


@pytest.fixture(autouse=True)
def saved_file(tmp_path, monkeypatch) -> Path:
    """A temp file as the saved-items store for every test: the stars read it; never the real one."""
    fake = tmp_path / "saved_items.json"
    monkeypatch.setattr(saved_items, "SAVED_FILE", fake)
    monkeypatch.setattr(saved_items, "_saved_stamp", None)
    saved_items.SAVE_CANDIDATES.clear()
    yield fake
    saved_items.SAVE_CANDIDATES.clear()


@pytest.fixture
def feeds(tmp_path, monkeypatch) -> dict[str, dict]:
    """Three feeds on disk: Hacker News (5 items, one page, the newest of all), Kagi Science (120 items, three pages) and Podcasts (nothing yet)."""
    data = {HN: _records(5, HN, "Post"), KAGI: _records(120, KAGI, "Paper", start_hours_ago=6), POD: []}
    paths = {HN: tmp_path / "hackernews.json", KAGI: tmp_path / "kagi_science.json", POD: tmp_path / "podcasts.json"}
    for key, path in paths.items():
        _write(path, data[key])
    config = {HN: _config(HN, paths[HN], "Hacker News"), KAGI: _config(KAGI, paths[KAGI], "Kagi Science"), POD: _config(POD, paths[POD], "Podcasts")}
    monkeypatch.setattr(tab, "FEEDS_SOURCES_CONFIG", config)
    monkeypatch.setattr(tab, "FEEDS_TAB_DEFINITIONS", [{"label": "Hacker News", "keys": HN}, {"label": "Kagi Science", "keys": KAGI}, {"label": "Podcasts", "keys": POD}])
    tab._feeds_cache.invalidate()
    yield config
    tab._feeds_cache.invalidate()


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


def _classed(root, *classes) -> set[str]:
    """Ids of the components carrying one of ``classes``."""
    return {node.id for node in _walk(root) if isinstance(getattr(node, "id", None), str) and set(classes) & set(str(getattr(node, "className", "")).split())}


def _texts(root) -> str:
    return " ".join(node for node in _walk(root) if isinstance(node, str))


def _tables(root) -> list:
    return [node for node in _walk(root) if isinstance(node, dbc.Table)]


def _buttons(root) -> list:
    return [node for node in _walk(root) if isinstance(node, html.Button)]


def _app() -> dash.Dash:
    app = dash.Dash("test-feeds", external_stylesheets=[dbc.themes.BOOTSTRAP])
    app.layout = tab.render_feeds_tab()
    tab.register_feeds_callbacks(app)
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
    return [re.sub(r"@\w+$", "", spec).rsplit(".", 1)[0]]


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


def _entry(component_id, prop: str, value) -> dict:
    return {"id": component_id, "property": prop, "value": value}


def _open(app, subtab_id: str, stores=None) -> dict:
    """The browser telling the dispatcher that the subtab bar now shows ``subtab_id``."""
    states = [_entry(f"{search_id}-activate", "data", marked) for search_id, marked in stores] if stores else None
    return _post(app, _callback(app, "-activate.data"), [_entry(TAB_BAR, "active_tab", subtab_id)], [f"{TAB_BAR}.active_tab"], states)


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


def _json_text(node, shown: bool = False, join: str = " ") -> str:
    """What Dash will show in a serialized component tree: the strings under a ``children`` key, not the other props.

    With ``join=""`` a highlighted title reads whole again: the search term splits it into segments.
    """
    if isinstance(node, str):
        return node if shown else ""
    if isinstance(node, list):
        return join.join(_json_text(item, shown, join) for item in node)
    if isinstance(node, dict):
        return join.join(_json_text(value, shown or key == "children", join) for key, value in node.items() if key in ("children", "props"))
    return ""


def _json_flat(node) -> str:
    return _json_text(node, join="")


def _json_rows(node) -> int:
    """Rows of the serialized tables in ``node``: one ``Tr`` per row, and one more per table for the header."""
    nodes = list(_json_all(node))
    return sum(node.get("type") == "Tr" for node in nodes) - sum(node.get("type") == "Table" for node in nodes)


def _json_prop(node, prop: str):
    return node["props"].get(prop)


# ---------------------------------------------------------------------------
# What a feed shows of itself
# ---------------------------------------------------------------------------


def test_the_loader_sorts_each_feed_newest_first_and_names_its_source(feeds):
    data = tab.get_feeds_data()

    assert set(data) == {HN, KAGI, POD} and data[POD] == []
    assert [item["title"] for item in data[HN]] == ["Post 004", "Post 003", "Post 002", "Post 001", "Post 000"]
    assert data[HN][0]["_feeds_sort"] == NOW - timedelta(hours=1) and data[KAGI][0]["title"] == "Paper 119"
    # A record that repeats its own key says less than the feed's name; one that names a site or a show says more.
    assert data[KAGI][0]["source_display_name"] == "Kagi Science"
    assert tab._display_source({"source": "example.com"}, HN, "Hacker News") == "example.com"
    # An episode's source is the reader's identifier of its program: the map names it (T-411); a program it does not know shows as it comes.
    assert tab._display_source({"source": "TalkPython"}, POD, "Podcasts") == "Talk Python To Me"
    assert tab._display_source({"source": "a_program_no_reader_listed"}, POD, "Podcasts") == "a_program_no_reader_listed"
    # A site a story links to that the map knows reads as that site's name, as in the News tab.
    assert tab._display_source({"source": "kdnuggets.com"}, HN, "Hacker News") == "KDnuggets"
    assert tab._display_source({"source": None}, HN, "Hacker News") == "Hacker News"
    # What a page shows is computed once per cache period, and the file on disk is not what the cache holds.
    assert "_feeds_sort" not in json.loads(Path(feeds[HN]["path"]).read_text(encoding="utf-8"))[0]


def test_the_fuente_column_shows_the_program_of_an_episode():
    """The Fuente cell of an episode shows the name of its program, never the reader's identifier of it (T-411)."""
    episode = {"title": "Episode 900", "url": "https://example.com/ep/900", "source": "TalkPython", "published_at": NOW.isoformat()}
    episode["source_display_name"] = tab._display_source(episode, POD, "Podcasts")

    texts = _texts(tab._results_table([episode]))

    assert "Talk Python To Me" in texts and "TalkPython" not in texts


def test_the_cache_is_shared_for_a_minute_and_refreshed_on_demand(feeds, monkeypatch):
    calls = []
    real = tab._load_feeds

    def counting():
        calls.append(1)
        return real()

    monkeypatch.setattr(tab, "_load_feeds", counting)
    tab.get_feeds_data()
    tab.get_feeds_data()
    assert len(calls) == 1
    tab.get_feeds_data(force_refresh=True)
    assert len(calls) == 2


def test_hacker_news_and_indie_hackers_rows_show_votes_and_comments():
    row = {"title": "T", "url": "https://example.com/t", "metadata": {"points": 340, "comments_count": 186, "hn_id": "1"}}

    assert _texts(tab._meta_line(row)) == "▲ 340 · 💬 186"
    # The Indie Hackers site names its counts differently (score / num_comments) and leaves out the ones a post has none of
    indie = {"title": "T", "url": "https://example.com/i", "metadata": {"api_source": "indiehackers_site", "score": 12, "num_comments": None}}
    assert _texts(tab._meta_line(indie)) == "▲ 12"
    assert tab._meta_line({"title": "T", "metadata": {"api_source": "rss"}}) is None
    assert tab._meta_line({"title": "T"}) is None


# ---------------------------------------------------------------------------
# Layout: a shell per feed, nothing of the records
# ---------------------------------------------------------------------------


def test_the_layout_holds_a_shell_per_feed_and_neither_record_nor_table(feeds):
    layout = tab.render_feeds_tab()

    assert _tables(layout) == []
    assert "Post 004" not in _texts(layout) and "Paper 119" not in _texts(layout)
    for search_id in (SID_HN, SID_KAGI, SID_POD):
        assert _by_id(layout, f"{search_id}-page")[0].data is None  # empty until the page is first built
        assert _by_id(layout, f"{search_id}-activate")[0].data == 0
        assert _texts(_by_id(layout, f"{search_id}-results")[0]) == ""  # empty until its controller fills it: the spinner of the zone says the rest (T-521)
    # A feed without a file keeps its subtab: it is configured, so it will have data one day.
    bar = _by_id(layout, TAB_BAR)[0]
    assert [subtab.tab_id for subtab in bar.children] == ["feeds-tab-hackernews", "feeds-tab-kagi_science", "feeds-tab-podcasts", "feeds-tab-global"]
    assert [subtab.label for subtab in bar.children] == ["Hacker News", "Kagi Science", "Podcasts", "🔎 Global"]
    assert bar.active_tab == "feeds-tab-hackernews"  # the first one is the one in view, so the one built on opening


def test_the_tab_carries_its_toolbar_download_and_star_plumbing(feeds):
    layout = tab.render_feeds_tab()

    assert "Feeds" in _texts(layout)
    assert _classed(layout, "wt-mark-all-read") == {"feeds-mark-all-read"}
    assert _classed(layout, "wt-toggle-hide-read") == {"feeds-toggle-hide-read"}
    assert _classed(layout, "wt-read-count") == {"feeds-read-count"}
    assert len(_by_id(layout, "feeds-export-download")) == 1
    assert len(_by_id(layout, tab.FEEDS_SAVE_REQUEST_ID)) == 1
    (outcome,) = _by_id(layout, tab.FEEDS_SAVE_OUTCOME_ID)
    assert outcome.hidden is True and "wt-save-outcome" in outcome.className  # what kg_state.js looks for


def test_the_size_of_the_layout_does_not_follow_the_size_of_the_feeds(tmp_path, monkeypatch):
    def layout_bytes(count: int) -> int:
        path = tmp_path / "hackernews.json"
        _write(path, _records(count, HN))
        monkeypatch.setattr(tab, "FEEDS_SOURCES_CONFIG", {HN: _config(HN, path, "Hacker News")})
        monkeypatch.setattr(tab, "FEEDS_TAB_DEFINITIONS", [{"label": "Hacker News", "keys": HN}])
        tab._feeds_cache.invalidate()
        return len(_app().server.test_client().get("/_dash-layout").data)

    small, large = layout_bytes(5), layout_bytes(5000)

    assert small == large
    assert large < 40_000  # one page of 50 rows is about 85,000 bytes: no table is in there
    tab._feeds_cache.invalidate()


def test_search_boxes_wait_for_a_pause_in_typing(feeds):
    boxes = [node for node in _walk(tab.render_feeds_tab()) if isinstance(node, dbc.Input) and str(getattr(node, "id", "")).startswith("feeds-search-")]

    assert len(boxes) == 3
    assert {box.debounce for box in boxes} == {tab.FEEDS_SEARCH_DEBOUNCE_MS}


def test_every_input_of_every_controller_is_in_the_layout(feeds):
    layout = tab.render_feeds_tab()
    app = _app()
    in_page = _ids(layout)
    controllers = [cb for cb in app._callback_list if cb["output"].lstrip(".").startswith("feeds-search-") and "-results.children" in cb["output"]]

    assert {cb["inputs"][0]["id"] for cb in controllers} == {SID_HN, SID_KAGI, SID_POD}  # one per feed, file or not
    for cb in controllers:
        assert all(spec["id"] in in_page for spec in cb["inputs"] + cb["state"]), cb["output"]
    for search_id in (SID_HN, SID_KAGI, SID_POD):
        # Hidden while a feed fits on one page, never absent: the controller listens to both buttons, and Dash refuses
        # to fire a callback whose Input is not in the page.
        assert [button.id for button in _walk(_by_id(layout, f"{search_id}-pager")[0]) if isinstance(button, dbc.Button)] == [f"{search_id}-prev", f"{search_id}-next"]


# ---------------------------------------------------------------------------
# Wiring: one dispatcher on the bar, idle until its subtab is opened
# ---------------------------------------------------------------------------


def test_only_the_dispatcher_listens_to_the_subtab_bar(feeds):
    listening = [cb for cb in _app()._callback_list if {"id": TAB_BAR, "property": "active_tab"} in cb["inputs"]]

    assert len(listening) == 1
    assert _output_ids(listening[0]) == [f"{SID_HN}-activate", f"{SID_KAGI}-activate", f"{SID_POD}-activate"]
    assert listening[0]["prevent_initial_call"] is False  # it also runs when the tab first renders, to open the subtab in view


def test_activation_marks_only_the_open_subtab(feeds):
    no = dash.no_update

    assert tab._feeds_activation("feeds-tab-hackernews") == (1, no, no)
    assert tab._feeds_activation("feeds-tab-kagi_science") == (no, 1, no)
    assert tab._feeds_activation("feeds-tab-global") == (no, no, no)  # Global is not a feed: nothing to build


def test_opening_the_tab_builds_the_first_subtab_and_only_that_one(feeds):
    app = _app()

    assert _open(app, "feeds-tab-hackernews") == {f"{SID_HN}-activate.data": 1}

    built = _fire(app, SID_HN, activate=1, changed=f"{SID_HN}-activate.data")
    assert _json_rows(built[f"{SID_HN}-results.children"]) == 5
    shown = _json_text(built[f"{SID_HN}-results.children"])
    assert "Post 004" in shown and "Post 003" in shown and "Hacker News" in shown  # newest first, the feed named
    assert built[f"{SID_HN}-page.data"] == 1
    assert _json_prop(built[f"{SID_HN}-pager.children"], "hidden") is True  # five items fit on one page

    # The other shells arrive in the same response as what their controllers write, and the dispatcher left their
    # stores alone; shown its new components, a controller has nothing to do.
    assert _fire(app, SID_KAGI) == {}


def test_a_subtab_is_built_when_it_is_first_opened_and_kept_afterwards(feeds):
    app = _app()
    _open(app, "feeds-tab-hackernews")
    _fire(app, SID_HN, activate=1, changed=f"{SID_HN}-activate.data")

    assert _open(app, "feeds-tab-kagi_science") == {f"{SID_KAGI}-activate.data": 1}  # Hacker News's store is left alone

    first = _fire(app, SID_KAGI, activate=1, changed=f"{SID_KAGI}-activate.data")
    assert _json_rows(first[f"{SID_KAGI}-results.children"]) == tab.MAX_ITEMS_PER_TAB
    shown = _json_text(first[f"{SID_KAGI}-results.children"])
    assert "Paper 119" in shown and "Paper 070" in shown and "Paper 069" not in shown
    assert _json_text(first[f"{SID_KAGI}-pager.children"]) == "← Anterior Mostrando 50 de 120 · Página 1 de 3 Siguiente →"
    assert _json_prop(first[f"{SID_KAGI}-pager.children"], "hidden") is None  # shown: three pages to walk

    # Back to a subtab that already has its table, with the stores as the page holds them: the dispatcher leaves
    # every store alone, so nothing is sent again. (``_open`` without states: asked blind, the dispatcher answers 1.)
    stores = [(SID_HN, 1), (SID_KAGI, 1), (SID_POD, None)]
    assert _open(app, "feeds-tab-hackernews", stores) == {}
    assert _fire(app, SID_HN, activate=1, page=1, changed=f"{SID_HN}-activate.data") == {}  # and a controller woken by its own store stays idle


def test_the_trigger_rule_of_a_controller(feeds):
    activate, search = f"{SID_HN}-activate", SID_HN

    assert tab._feeds_trigger(search, 0, None, SID_HN) is None  # not opened yet: nothing builds it
    assert tab._feeds_trigger(activate, 1, None, SID_HN) == search  # first build: page 1
    assert tab._feeds_trigger(activate, 1, 2, SID_HN) is None  # marked again after it was built
    for own in (search, f"{SID_HN}-clear", f"{SID_HN}-prev", f"{SID_HN}-next"):
        assert tab._feeds_trigger(own, 1, 2, SID_HN) == own
    assert tab._feeds_trigger(SID_KAGI, 1, 2, SID_HN) is None  # another subtab's control


def test_prev_and_next_move_one_page_and_a_new_search_starts_over(feeds):
    app = _app()
    _open(app, "feeds-tab-kagi_science")
    _fire(app, SID_KAGI, activate=1, changed=f"{SID_KAGI}-activate.data")

    second = _fire(app, SID_KAGI, page=1, activate=1, clicks=(None, 1), changed=f"{SID_KAGI}-next.n_clicks")
    assert second[f"{SID_KAGI}-page.data"] == 2
    assert "Paper 069" in _json_text(second[f"{SID_KAGI}-results.children"]) and "Paper 070" not in _json_text(second[f"{SID_KAGI}-results.children"])
    assert _json_text(second[f"{SID_KAGI}-pager.children"]) == "← Anterior Mostrando 50 de 120 · Página 2 de 3 Siguiente →"

    third = _fire(app, SID_KAGI, page=2, activate=1, clicks=(1, 2), changed=f"{SID_KAGI}-next.n_clicks")
    assert third[f"{SID_KAGI}-page.data"] == 3 and _json_text(third[f"{SID_KAGI}-pager.children"]) == "← Anterior Mostrando 20 de 120 · Página 3 de 3 Siguiente →"
    beyond = _fire(app, SID_KAGI, page=3, activate=1, clicks=(1, 3), changed=f"{SID_KAGI}-next.n_clicks")
    assert beyond[f"{SID_KAGI}-page.data"] == 3  # clamped at the last page
    back = _fire(app, SID_KAGI, page=3, activate=1, clicks=(2, 3), changed=f"{SID_KAGI}-prev.n_clicks")
    assert back[f"{SID_KAGI}-page.data"] == 2

    searched = _fire(app, SID_KAGI, term="Paper 11", page=2, activate=1, changed=f"{SID_KAGI}.value")
    assert searched[f"{SID_KAGI}-page.data"] == 1  # a new search starts over
    shown = _json_text(searched[f"{SID_KAGI}-results.children"])
    assert "🔎 10 resultados en Kagi Science para 'Paper 11'" in shown
    titles = _json_flat(searched[f"{SID_KAGI}-results.children"])  # the highlight splits a title into segments
    assert "Paper 119" in titles and "Paper 110" in titles and "Paper 109" not in titles
    assert _json_prop(searched[f"{SID_KAGI}-pager.children"], "hidden") is True  # ten results fit on one page


def test_a_search_that_matches_nothing_and_a_feed_without_data_say_so(feeds):
    app = _app()
    _open(app, "feeds-tab-hackernews")
    _fire(app, SID_HN, activate=1, changed=f"{SID_HN}-activate.data")

    missed = _fire(app, SID_HN, term="zzz-no-match", page=1, activate=1, changed=f"{SID_HN}.value")
    assert _json_rows(missed[f"{SID_HN}-results.children"]) == 0
    assert "Ningún elemento de Hacker News coincide con 'zzz-no-match'." in _json_text(missed[f"{SID_HN}-results.children"])

    _open(app, "feeds-tab-podcasts")
    empty = _fire(app, SID_POD, activate=1, changed=f"{SID_POD}-activate.data")
    assert "Sin datos de Podcasts todavía." in _json_text(empty[f"{SID_POD}-results.children"])
    assert "Sin elementos." in _json_text(empty[f"{SID_POD}-pager.children"])


def test_the_clear_button_empties_the_search_box(feeds):
    app = _app()
    callback = next(cb for cb in app._callback_list if cb["output"].startswith(f"{SID_HN}.value@"))

    assert _post(app, callback, [_entry(f"{SID_HN}-clear", "n_clicks", None)], [f"{SID_HN}-clear.n_clicks"]) == {}  # inserted, not clicked
    assert _post(app, callback, [_entry(f"{SID_HN}-clear", "n_clicks", 1)], [f"{SID_HN}-clear.n_clicks"]) == {f"{SID_HN}.value": ""}


def test_a_feed_that_stopped_publishing_says_so_above_its_rows(feeds):
    path = Path(feeds[KAGI]["path"])
    _write(path, _records(5, KAGI, "Old", start_hours_ago=30 * 24))
    tab._feeds_cache.invalidate()
    app = _app()
    _open(app, "feeds-tab-kagi_science")

    built = _fire(app, SID_KAGI, activate=1, changed=f"{SID_KAGI}-activate.data")

    assert f"⚠️ Kagi Science lleva sin publicar nada nuevo desde el {(NOW - timedelta(hours=30 * 24)):%d/%m/%Y}." in _json_text(built[f"{SID_KAGI}-results.children"])
    assert _json_rows(built[f"{SID_KAGI}-results.children"]) == 5  # the old items are still listed


# ---------------------------------------------------------------------------
# Rows: read state, NUEVO badge and the star
# ---------------------------------------------------------------------------


def test_rows_carry_the_read_state_key_and_the_date_the_badges_read(feeds):
    items = tab.get_feeds_data()[HN]
    table = tab._results_table(items[:2])
    rows = [node for node in _walk(table) if isinstance(node, html.Tr)][1:]

    assert [getattr(row, "data-item-hash", None) for row in rows] == [saved_items.item_hash(item["url"], item["title"]) for item in items[:2]]
    assert [getattr(row, "data-kg-date", None) for row in rows] == [garden._kg_date_iso(item) for item in items[:2]]
    assert [row.to_plotly_json()["props"]["data-item-hash"] for row in rows] == [getattr(row, "data-item-hash") for row in rows]  # serialized, so the browser sees it
    assert [star.children for star in _buttons(table)] == ["☆", "☆"]


def test_a_star_click_is_persisted_and_answered_with_the_state_on_disk(feeds, saved_file):
    item = tab.get_feeds_data()[HN][0]
    (star,) = _buttons(tab._results_table([item]))
    h = getattr(star, "data-kg-hash")

    assert getattr(star, "data-kg-store") == tab.FEEDS_SAVE_REQUEST_ID and getattr(star, "data-kg-saved") == "0"
    assert saved_items.SAVE_CANDIDATES[h]["tab"] == "feeds"

    app = _app()
    outcome = _callback(app, f"{tab.FEEDS_SAVE_OUTCOME_ID}.children")
    click = lambda n: _post(app, outcome, [_entry(tab.FEEDS_SAVE_REQUEST_ID, "data", {"hash": h, "n": n})], [f"{tab.FEEDS_SAVE_REQUEST_ID}.data"])  # noqa: E731
    assert click(1) == {f"{tab.FEEDS_SAVE_OUTCOME_ID}.children": f"1|{h}|1"}
    (record,) = json.loads(saved_file.read_text(encoding="utf-8"))
    assert (record["title"], record["tab"], record["url"]) == ("Post 004", "feeds", item["url"])  # the origin is written for the Guardados list

    (star_again,) = _buttons(tab._results_table([item]))
    assert (star_again.children, getattr(star_again, "data-kg-saved")) == ("★", "1")
    assert click(2) == {f"{tab.FEEDS_SAVE_OUTCOME_ID}.children": f"2|{h}|0"}  # unstar: the record is on disk now, so the lookup goes there
    assert json.loads(saved_file.read_text(encoding="utf-8")) == []


def test_an_unknown_star_changes_nothing_and_says_so(feeds, saved_file):
    app = _app()
    outcome = _callback(app, f"{tab.FEEDS_SAVE_OUTCOME_ID}.children")
    request = {"hash": "not-a-known-hash", "n": 1}

    assert _post(app, outcome, [_entry(tab.FEEDS_SAVE_REQUEST_ID, "data", request)], [f"{tab.FEEDS_SAVE_REQUEST_ID}.data"]) == {f"{tab.FEEDS_SAVE_OUTCOME_ID}.children": "1|not-a-known-hash|0"}
    assert not saved_file.exists()


def test_the_star_callback_reads_the_request_store_and_answers_in_the_outcome_element(feeds):
    listening = [cb for cb in _app()._callback_list if {"id": tab.FEEDS_SAVE_REQUEST_ID, "property": "data"} in cb["inputs"]]

    (entry,) = listening
    assert entry["output"] == f"{tab.FEEDS_SAVE_OUTCOME_ID}.children"
    assert entry["prevent_initial_call"] is True


def test_the_star_script_writes_the_store_a_star_names():
    js = (JS / "kg_state.js").read_text(encoding="utf-8")

    assert "data-kg-store" in js and "wt-save-outcome" in js
    assert tab.FEEDS_SAVE_REQUEST_ID not in js and tab.FEEDS_SAVE_OUTCOME_ID not in js  # the garden's script knows nothing of this tab: the star and the outcome carry what it needs


def test_the_read_state_script_binds_the_toolbars_by_class(feeds):
    js = (JS / "read_state.js").read_text(encoding="utf-8")

    assert '"wt-mark-all-read"' in js and '"wt-toggle-hide-read"' in js and '"wt-read-count"' in js
    assert 'getElementById("news-' not in js  # no toolbar is bound by id any more: News and Feeds share the classes
    assert _classed(news_tab.render_news_tab(), *TOOLBAR_CLASSES) == {"news-mark-all-read", "news-toggle-hide-read", "news-read-count"}
    assert _classed(tab.render_feeds_tab(), *TOOLBAR_CLASSES) == {"feeds-mark-all-read", "feeds-toggle-hide-read", "feeds-read-count"}


def test_the_read_state_script_says_so_when_every_row_of_a_table_is_hidden():
    js = (JS / "read_state.js").read_text(encoding="utf-8")

    assert 'var NOTE_CLASS = "wt-all-read-note";' in js  # a bare header reads as an empty feed: the note tells "all read" apart
    assert "holder.after(note);" in js and "note.remove();" in js
    assert "updateNotes(hide);" in js  # on every pass, so the note leaves with the toggle or with a new page


def test_the_read_state_script_marks_only_the_rows_on_screen():
    """News keeps its twelve subtabs in the DOM, the closed ones unrendered: one click read every one of them (T-518)."""
    js = (JS / "read_state.js").read_text(encoding="utf-8")
    (body,) = re.findall(r"function markAllVisible\(\) \{(.*?)\n  \}", js, flags=re.S)

    assert "if (row.getClientRects().length === 0) return;" in body, "a row that is not on screen is marked as read again"
    assert body.index("getClientRects()") < body.index("set.add("), "the rows off screen are skipped before any is added"
    assert js.count("getClientRects()") == 1, "only the mark takes what is on screen: apply() still goes over every row of the document"


# ---------------------------------------------------------------------------
# Export and the global search
# ---------------------------------------------------------------------------


def _export(app, key: str, clicks) -> dict:
    sid = json.dumps({"keys": key, "type": "feeds-export"}, sort_keys=True, separators=(",", ":"))
    return _post(app, _callback(app, "feeds-export-download.data"), [[_entry(sid, "n_clicks", clicks)]], [f"{sid}.n_clicks"])


def test_the_export_button_acts_on_a_click_and_not_on_its_insertion(feeds):
    app = _app()

    assert _export(app, HN, None) == {}  # inserted with its subtab, not clicked

    download = _export(app, HN, 1)["feeds-export-download.data"]
    assert download["filename"] == f"watchtower_feeds_{HN}.csv"
    rows = list(csv.DictReader(io.StringIO(download["content"])))
    assert [row["title"] for row in rows] == [f"Post {n:03d}" for n in (4, 3, 2, 1, 0)]  # the whole feed, newest first
    assert rows[0]["url"] == "https://example.com/Post/004" and rows[0]["source"] == "hackernews"


def test_the_export_of_a_feed_without_records_downloads_nothing(feeds):
    assert _export(_app(), POD, 1) == {}


def _global(app, term: str, days: str = "all", changed="feeds-global-search-input.value"):
    callback = _callback(app, "feeds-global-results.children")
    return _post(app, callback, [_entry("feeds-global-search-input", "value", term), _entry("feeds-global-range", "value", days)], [changed])["feeds-global-results.children"]


def test_the_global_search_lists_every_feed_newest_first(feeds):
    app = _app()

    assert "Escribe un término para buscar en los 3 feeds a la vez." in _texts(_by_id(tab.render_feeds_tab(), "feeds-global-results")[0])  # before any search
    assert "Escribe un término para comenzar." in _json_text(_global(app, "  "))  # spaces are no term
    assert "Sin resultados para 'zzz' en los feeds." in _json_text(_global(app, "zzz"))

    both = _global(app, "0")
    assert _json_rows(both) == 5 + 111  # Post 000 to 004; every Paper but 111 to 119
    assert "🔎 116 resultados de 2 fuentes para '0'" in _json_text(both)
    flat = _json_flat(both)
    assert flat.index("Post 004") < flat.index("Post 000") < flat.index("Paper 110") < flat.index("Paper 100") < flat.index("Paper 000")  # newest first across feeds


def test_the_global_search_filters_by_date(feeds):
    path = Path(feeds[KAGI]["path"])
    _write(path, _records(120, KAGI, "Paper", start_hours_ago=40 * 24))  # every Paper 40 days old or more
    tab._feeds_cache.invalidate()
    app = _app()

    recent = _global(app, "0", "7d", "feeds-global-range.value")
    assert _json_rows(recent) == 5 and "🔎 5 resultados de 1 fuentes para '0' (últimos 7 días)" in _json_text(recent)  # the Posts, and no Paper
    assert _json_rows(_global(app, "0", "30d", "feeds-global-range.value")) == 5  # nor within 30
    assert _json_rows(_global(app, "0", "all", "feeds-global-range.value")) == 116 and "(últimos" not in _json_text(_global(app, "0", "all"))


def test_the_global_search_caps_its_table_and_says_so(feeds, monkeypatch):
    monkeypatch.setattr(tab, "GLOBAL_RESULTS_CAP", 3)

    capped = _global(_app(), "Paper")

    assert _json_rows(capped) == 3
    assert "🔎 120 resultados de 1 fuentes para 'Paper'; se listan los 3 más recientes" in _json_text(capped)
    assert "Paper 119" in _json_flat(capped) and "Paper 117" in _json_flat(capped) and "Paper 116" not in _json_flat(capped)


def test_the_global_search_of_the_feeds_covers_podcasts(tmp_path, monkeypatch):
    """Podcasts left the garden for this tab (T-131): its episodes are searched here."""
    path = tmp_path / "podcasts.json"
    _write(path, [{"title": "Episode about kubernetes", "url": "https://example.com/ep", "source": "Syntax", "published_at": "2026-11-29T10:00:00+00:00"}])
    monkeypatch.setattr(tab, "FEEDS_SOURCES_CONFIG", {POD: _config(POD, path, "Podcasts")})
    monkeypatch.setattr(tab, "FEEDS_TAB_DEFINITIONS", [{"label": "Podcasts", "keys": POD}])
    tab._feeds_cache.invalidate()

    found = tab.global_search_content("kubernetes", "all", tab.get_feeds_data())

    assert "Episode about" in _texts(found) and "kubernetes" in _texts(found) and "1 resultados de 1 fuentes" in _texts(found) and "Syntax" in _texts(found)  # the highlight splits the title
    tab._feeds_cache.invalidate()


def test_a_date_range_skips_undated_items():
    undated = {"title": "T", "url": "https://example.com/t", "_feeds_sort": tab._NO_DATE}
    recent = {"title": "R", "_feeds_sort": NOW - timedelta(days=2)}
    old = {"title": "O", "_feeds_sort": NOW - timedelta(days=20)}

    assert [tab._published_within(item, 7 * 86400, NOW) for item in (undated, recent, old)] == [False, True, False]
    assert all(tab._published_within(item, None, NOW) for item in (undated, recent, old))  # "Todo"


# ---------------------------------------------------------------------------
# What moved where
# ---------------------------------------------------------------------------


def test_every_feed_is_a_subtab_and_every_subtab_a_feed():
    tab_keys = [tab_def["keys"] for tab_def in tab.FEEDS_TAB_DEFINITIONS]

    assert sorted(tab_keys) == sorted(data_loader.FEEDS_SOURCES_CONFIG)
    assert len(set(tab_keys)) == len(tab_keys)
    assert "-" not in "".join(tab_keys)  # the export splits a subtab's keys on "-"


def test_the_feeds_left_news_and_the_garden():
    news_labels = [tab_def["label"] for tab_def in news_tab.NEWS_TAB_DEFINITIONS]
    garden_keys = [tab_def["keys"] for tab_def in garden.KNOWLEDGE_TAB_DEFINITIONS]

    assert not {"Hacker News", "Indie Hackers", "Medium", "Medium GenAI", "Kagi Science", "Kagi Gaming"} & set(news_labels)
    assert "AI News" in news_labels and "FutureTools & Ben's Bites" not in news_labels  # T-129
    assert next(tab_def for tab_def in news_tab.NEWS_TAB_DEFINITIONS if tab_def["label"] == "AI News")["keys"] == ["futuretools", "bensbites"]
    assert "podcasts" not in garden_keys and "product_hunt" not in garden_keys
    # The order is the one the user listed (T-131); "Medium" is the general source and "Medium GenAI" the tag feed it sits next to.
    assert [tab_def["label"] for tab_def in tab.FEEDS_TAB_DEFINITIONS] == ["Hacker News", "Medium", "Indie Hackers", "Medium GenAI", "Kagi Science", "Kagi Gaming", "Podcasts"]
    # The API keeps serving every feed where it served it before the tab existed.
    assert set(data_loader.FEEDS_SOURCES_CONFIG) - {"podcasts"} <= set(data_loader.NEWS_SOURCES_CONFIG)
    assert "podcasts" in data_loader.KNOWLEDGE_SOURCES_CONFIG
    assert data_loader.FEEDS_SOURCES_CONFIG["podcasts"] is data_loader.KNOWLEDGE_SOURCES_CONFIG["podcasts"]  # one config, not a copy to keep in step


def test_the_global_search_of_news_no_longer_covers_the_feeds(monkeypatch):
    """A feed with a tab of its own is searched there; the News search covers what News shows."""
    app = dash.Dash("test-news-global", external_stylesheets=[dbc.themes.BOOTSTRAP])
    app.layout = news_tab.render_news_tab()
    news_tab.register_news_search_callbacks(app)
    callback = _callback(app, "news-global-results.children")
    search = lambda: _json_text(_post(app, callback, [_entry("news-global-search-input", "value", "zfs"), _entry("news-global-range", "value", "all")], ["news-global-search-input.value"])["news-global-results.children"])  # noqa: E731
    hackernews = [{"title": "A post about zfs", "url": "https://example.com/1", "source": "example.com", "published_at": "2026-11-29T10:00:00+00:00"}]
    data = {key: [] for key in news_tab._ALL_NEWS_SOURCES} | {HN: hackernews}
    monkeypatch.setattr(news_tab, "get_all_news_data", lambda: data)

    assert news_tab._NEWS_SEARCH_SOURCES.keys() == news_tab._ALL_NEWS_SOURCES.keys() - data_loader.FEEDS_SOURCES_CONFIG.keys()
    assert "A post about zfs" not in search()
    data["tldr"] = [{"title": "A newsletter about zfs", "url": "https://example.com/2", "published_at": "2026-11-29T10:00:00+00:00"}]
    assert "A newsletter about zfs" in _json_flat(_post(app, callback, [_entry("news-global-search-input", "value", "zfs"), _entry("news-global-range", "value", "all")], ["news-global-search-input.value"])["news-global-results.children"])


def test_news_and_feeds_share_no_component_id(feeds):
    """Only one main tab is in the page at a time, but two layouts with an id in common would trade callbacks the day that changes."""
    news_ids = _ids(news_tab.render_news_tab())
    feeds_ids = _ids(tab.render_feeds_tab())

    assert news_ids
    assert not news_ids & feeds_ids
    assert all(ident.startswith("feeds-") for ident in feeds_ids)
