"""The Skills & MCPs tab (T-141): six public rankings of agent skills and MCP servers, one subtab each.

The tab follows the Feeds pattern (T-136, T-170): the layout holds a shell per source, a dispatcher on the subtab
bar marks the subtab opened and only its controller builds a page. skills.sh and Linkly have a ranking per period,
switched with buttons the way Trendshift is in the garden (T-224). One table is on the page at a time (T-250): a
clientside prune drops the page of a subtab when it is left, and coming back builds it again where it was, as in
the garden (T-168). The callbacks are called the way the browser calls them, POST /_dash-update-component on a Dash
app through Flask's test client, so what ``dash.ctx`` holds is Dash's own and not a mock.
Fixtures only: the ranking files live under tmp_path and the saved-items store is a temp file; nothing under data/
is read or written.
"""

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import dash
import dash_bootstrap_components as dbc
import pytest
from dash import dcc, html

import src.web.dashboard.components.skills_mcp_tab as tab
from src.services import data_loader
from src.watchers import data_freshness_watcher
from src.web.dashboard.components import feeds_tab, news_tab, saved_items
from src.web.dashboard.components import knowledge_garden_tab as garden

SOURCES = ("skills_sh", "linkly", "smithery", "mcpso", "github_mcp", "artifacta")
SID = {source: f"skills-mcp-search-{source}" for source in SOURCES}
TAB_ID = {source: f"skills-mcp-tab-{source}" for source in SOURCES}
TAB_BAR = "skills-mcp-source-tabs"
REPO_ROOT = Path(__file__).resolve().parents[3]
KEYS = ("skills_sh_trending", "skills_sh_hot", "skills_sh_all_time", "linkly_best_skills", "linkly_top_repos", "smithery_servers", "mcpso_top_servers", "github_mcp_registry", "artifacta_top_servers")

# Relative to the clock, not a fixed day: the callbacks compare with datetime.now(), and a fixed date rots (T-215).
NOW = datetime.now(timezone.utc).replace(microsecond=0)


# ---------------------------------------------------------------------------
# Fixtures and small readers of component trees
# ---------------------------------------------------------------------------


def _record(key: str, n: int, prefix: str, hours_ago: int = 1) -> dict:
    """One record of the ranking ``key`` shaped as its ETL writes it: the common columns plus those of the ranking."""
    stamp = (NOW - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")
    common = {
        "source": key.split("_")[0],
        "title": f"{prefix} {n:03d}",
        "url": f"https://example.com/{prefix}/{n:03d}",
        "author": f"owner-{n % 7}",
        "description": f"A {prefix} about MCP servers, number {n:03d}",
        "platform": "x",
        "rank": n + 1,
        "snapshot_at": stamp,
        "first_seen": stamp,
    }
    odd = n % 2 == 1
    specifics = {
        "skills_sh_trending": {"skill_id": f"{prefix}-{n}", "repository": f"owner-{n}/repo", "period": "trending", "installs": 1000 + n, "installs_yesterday": None, "change": None, "is_official": not odd},
        "skills_sh_hot": {"skill_id": f"{prefix}-{n}", "repository": f"owner-{n}/repo", "period": "hot", "installs": 60 + n, "installs_yesterday": 10, "change": 50 + n, "is_official": False},
        "skills_sh_all_time": {"skill_id": f"{prefix}-{n}", "repository": f"owner-{n}/repo", "period": "all_time", "installs": 4_000_000 + n, "installs_yesterday": None, "change": None, "is_official": True},
        "linkly_best_skills": {
            "skill_key": f"{'ss' if odd else 'ch'}:owner/{prefix}",
            "listing": "best_100",
            "skill": f"{prefix}-{n}",
            "platform": "skills.sh" if odd else "ClawHub",
            "installs": 50_000 + n if odd else None,
            "downloads_clawhub": None if odd else 1_200 + n,
            "downloads_skillhub": None,
            "score": 70.0 + n / 10,
            "category": "ai-agent",
            "rank_change_7d": None,
        },
        "linkly_top_repos": {
            "repository": f"owner-{n}/repo",
            "stars": 300_000 + n,
            "stars_1d": 800 + n,
            "pushed_at": "2026-11-30T00:00:00Z",
            "skills_tracked": 55,
            "topics": ["rust", "cli"],
            "rank_change_7d": 0,
        },
        "smithery_servers": {
            "qualified_name": f"owner-{n}/server-{n}",
            "use_count": 400_000 - n if n != 0 else None,
            "registry_rank": n + 1,
            "verified": n % 3 == 0,
            "by_smithery": n % 5 == 0,
            "homepage": "",
            "registered_at": "2026-04-22T22:02:16.040000Z",
        },
        "mcpso_top_servers": {"slug": f"{prefix}-{n}", "searches_per_month": 12_100 + n, "stars": 34_800 + n, "score": 84, "data_as_of": "2026-12-01"},
        "github_mcp_registry": {
            "registry_name": f"io.github.owner-{n}/repo",
            "repository": f"owner-{n}/repo",
            "version": "1.0.0",
            "stars": 199_175 - n,
            "language": "Python",
            "license": "MIT License",
            "topics": [],
            "pushed_at": "2026-11-07T00:14:01Z",
            "repo_updated_at": "2026-11-07T00:14:01Z",
            "listed_total": 922,
        },
        "artifacta_top_servers": {
            "registry_name": f"io.github.owner-{n}/repo",
            "repository": f"owner-{n}/repo",
            "stars": 59_786,
            "npm_package": "pkg" if odd else "",
            "weekly_downloads": 2_941_333 if odd else None,
            "pushed_at": "2026-11-29T03:06:01Z",
            "score": 96.3,
            "generated_at": "2026-11-29T15:02:43Z",
        },
    }
    return {**common, **specifics[key]}


def _records(count: int, key: str, prefix: str, hours_ago: int = 1) -> list[dict]:
    return [_record(key, n, prefix, hours_ago) for n in range(count)]


def _write(path: Path, payload) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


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
def rankings(tmp_path, monkeypatch) -> dict[str, dict]:
    """The nine files under tmp_path, with a case for every state the tab meets.

    skills.sh Trending holds 5 skills (one page), Hot 3 and All time nothing; Linkly Best 100 holds 120 skills
    (three pages) and its repositories 2; Smithery 100 servers, five of which share a homepage; mcp.so an empty
    file; the GitHub registry no file at all; artifacta 4 servers.
    """
    servers = _records(100, "smithery_servers", "Server")
    for server in servers[:5]:
        server["url"] = "https://thenextgennexus.example"  # one homepage, five servers
    payloads = {
        "skills_sh_trending": _records(5, "skills_sh_trending", "Skill"),
        "skills_sh_hot": _records(3, "skills_sh_hot", "Hot"),
        "skills_sh_all_time": [],
        "linkly_best_skills": _records(120, "linkly_best_skills", "Best"),
        "linkly_top_repos": _records(2, "linkly_top_repos", "Repo"),
        "smithery_servers": servers,
        "mcpso_top_servers": [],
        "artifacta_top_servers": _records(4, "artifacta_top_servers", "Artifact"),
    }
    config = {}
    for key in KEYS:
        path = tmp_path / f"{key}_latest.json"
        if key in payloads:
            _write(path, payloads[key])
        entry = {"path": str(path), "name": key}
        if key.startswith("linkly"):
            entry.update({"credit": "Best Skills by Linkly AI", "credit_url": "https://github.com/LinklyAI/best-skills", "license": "CC BY 4.0", "license_url": "https://creativecommons.org/licenses/by/4.0/"})
        config[key] = entry
    monkeypatch.setattr(tab, "SKILLS_MCP_SOURCES_CONFIG", config)
    tab._cache.invalidate()
    yield config
    tab._cache.invalidate()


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


def _flat(root) -> str:
    """The strings of a component tree, joined without spaces: a highlighted title reads whole again."""
    return "".join(node for node in _walk(root) if isinstance(node, str))


def _tables(root) -> list:
    return [node for node in _walk(root) if isinstance(node, dbc.Table)]


def _buttons(root) -> list:
    return [node for node in _walk(root) if isinstance(node, html.Button)]


def _app() -> dash.Dash:
    app = dash.Dash("test-skills-mcp", external_stylesheets=[dbc.themes.BOOTSTRAP])
    app.layout = tab.render_skills_mcp_tab()
    tab.register_skills_mcp_callbacks(app)
    return app


def _ranking_buttons(source: str) -> list[str]:
    return [f"{SID[source]}-ranking-{key}" for key in tab._source(source)["rankings"]] if len(tab._source(source)["rankings"]) > 1 else []


# ---------------------------------------------------------------------------
# Calling the callbacks as the browser does
# ---------------------------------------------------------------------------


def _callback(app, marker: str) -> dict:
    """The server callback whose output spec contains ``marker``, as the app lists it for the renderer.

    The prune that empties the results of the subtabs left (T-250) is a clientside callback, and its outputs carry
    the same marker as the controllers': it is passed over.
    """
    return next(cb for cb in app._callback_list if marker in cb["output"] and not cb["clientside_function"])


def _outputs_of(cb) -> list[dict]:
    """What a callback writes, as ``id.prop`` parts: several for a multi-output, one otherwise.

    The output string of a duplicate output carries its ``@…`` suffix; the property the request lists does not.
    """
    if cb["output"].startswith(".."):
        return [dict(zip(("id", "property"), re.sub(r"@\w+$", "", part).rsplit(".", 1), strict=True)) for part in cb["output"][2:-2].split("...")]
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


def _fire(app, source: str, *, term="", page=None, view="list", ranking=None, activate=0, clicks=(None, None), ranking_clicks=None, view_clicks=None, changed="") -> dict:
    """The controller of ``source`` with its inputs as they are, woken by ``changed`` (an ``id.prop`` key) or by nothing."""
    sid = SID[source]
    buttons = _ranking_buttons(source)
    inputs = [_entry(sid, "value", term), _entry(f"{sid}-prev", "n_clicks", clicks[0]), _entry(f"{sid}-next", "n_clicks", clicks[1]), _entry(f"{sid}-activate", "data", activate)]
    inputs += [_entry(button, "n_clicks", n) for button, n in zip(buttons, ranking_clicks or [None] * len(buttons), strict=True)]
    inputs += [_entry(f"{sid}-view-toggle", "n_clicks", view_clicks)]
    states = [_entry(f"{sid}-page", "data", page), _entry(f"{sid}-view", "data", view)] + ([_entry(f"{sid}-ranking", "data", ranking)] if buttons else [])
    return _post(app, _callback(app, f"{sid}-results.children"), inputs, [changed] if changed else [], states)


def _build(app, source: str) -> dict:
    """Open the tab on ``source`` and build its first page, as a visit does."""
    _open(app, TAB_ID[source])
    return _fire(app, source, activate=1, changed=f"{SID[source]}-activate.data")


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


def _json_types(node) -> list[str]:
    return [node.get("type") for node in _json_all(node)]


def _json_prop(node, prop: str):
    return node["props"].get(prop)


# ---------------------------------------------------------------------------
# Data: every record of every file, addresses and all
# ---------------------------------------------------------------------------


def test_the_loader_reads_every_file_and_keeps_records_that_share_an_address(rankings):
    data = tab.get_rankings()

    assert set(data) == set(KEYS)
    # A registry lists servers, not addresses: five Smithery servers share a homepage, and all five are shown.
    assert len(data["smithery_servers"]) == 100
    # The order of the file is the ranking's order: nothing is re-sorted here.
    assert [item["title"] for item in data["linkly_best_skills"]] == [f"Best {n:03d}" for n in range(120)]
    assert data["skills_sh_all_time"] == [] and data["mcpso_top_servers"] == []  # an empty file
    assert data["github_mcp_registry"] == []  # no file yet: the ETL has not written one
    assert data["artifacta_top_servers"][0]["title"] == "Artifact 000"


def test_a_file_that_is_not_a_list_of_records_reads_as_nothing(rankings):
    path = Path(rankings["mcpso_top_servers"]["path"])

    _write(path, {"items": "not a list"})
    tab._cache.invalidate()
    assert tab.get_rankings()["mcpso_top_servers"] == []
    _write(path, ["a string", None, {"title": "Kept"}, 42])
    tab._cache.invalidate()
    assert tab.get_rankings()["mcpso_top_servers"] == [{"title": "Kept"}]
    path.write_text("not json", encoding="utf-8")
    tab._cache.invalidate()
    assert tab.get_rankings()["mcpso_top_servers"] == []


def test_the_cache_is_shared_for_a_minute_and_refreshed_on_demand(rankings, monkeypatch):
    calls = []
    real = tab._load_rankings

    def counting():
        calls.append(1)
        return real()

    monkeypatch.setattr(tab, "_load_rankings", counting)
    tab.get_rankings()
    tab.get_rankings()
    assert len(calls) == 1
    tab.get_rankings(force_refresh=True)
    assert len(calls) == 2


# ---------------------------------------------------------------------------
# What a row shows
# ---------------------------------------------------------------------------


def test_numbers_and_dates_read_in_spanish():
    assert tab._format_int(1_787_832) == "1.787.832" and tab._format_int(12100) == "12.100"
    assert tab._format_int(None) == "—" and tab._format_int(True) == "—" and tab._format_int("12") == "—"
    assert tab._format_score(77.26) == "77,3" and tab._format_score(84) == "84,0" and tab._format_score(None) == "—"
    assert tab._format_compact(34_800) == "34,8 K" and tab._format_compact(2_941_333) == "2,9 M" and tab._format_compact(900) == "900" and tab._format_compact(None) == "—"
    assert tab._format_date("2026-11-29T03:06:01Z") == "2026-11-29" and tab._format_date("2026-11-30T00:00:00Z") == "2026-11-30"
    assert tab._format_date(None) == "—" and tab._format_date("") == "—" and tab._format_date("yesterday") == "—"
    earlier = NOW - timedelta(hours=2)
    assert tab._format_stamp(earlier) == f"{earlier:%Y-%m-%d %H:%M} UTC"  # in UTC, whatever the zone it came in
    assert tab._format_stamp(earlier.astimezone(timezone(timedelta(hours=5)))) == f"{earlier:%Y-%m-%d %H:%M} UTC"
    assert tab._format_stamp(None) == "—"


def test_what_each_ranking_counts_and_dates():
    hot = _record("skills_sh_hot", 3, "Hot")
    assert tab._metric("skills_sh_hot", hot) == ("63", "+53 vs ayer")
    assert tab._metric("skills_sh_trending", _record("skills_sh_trending", 1, "Skill")) == ("1.001", "")
    best = _record("linkly_best_skills", 0, "Best")
    assert tab._metric("linkly_best_skills", best) == ("70,0", "1.200 descargas ClawHub")  # the count of its own platform
    assert tab._metric("linkly_best_skills", _record("linkly_best_skills", 1, "Best")) == ("70,1", "50.001 instalaciones")
    assert tab._metric("linkly_top_repos", _record("linkly_top_repos", 0, "Repo")) == ("300.000", "+800 en 24 h")  # a day's gain, not "today"
    assert tab._metric("smithery_servers", _record("smithery_servers", 0, "Server")) == ("—", "")  # a use count the registry did not give
    assert tab._metric("mcpso_top_servers", _record("mcpso_top_servers", 0, "Mcp")) == ("12.100", "34,8 K estrellas")
    assert tab._metric("github_mcp_registry", _record("github_mcp_registry", 0, "Gh")) == ("199.175", "")
    artifact = _record("artifacta_top_servers", 1, "Artifact")
    assert tab._metric("artifacta_top_servers", artifact) == ("96,3", "59,8 K estrellas · 2,9 M descargas npm/semana")
    assert tab._metric("artifacta_top_servers", _record("artifacta_top_servers", 0, "Artifact")) == ("96,3", "59,8 K estrellas")  # no npm package: no second figure
    # The date a ranking dates its rows by, and the column it goes under
    assert {key: (spec["date_header"], spec["date_field"]) for key, spec in tab.HEADERS.items()}["smithery_servers"] == ("Registrado", "registered_at")
    assert tab.HEADERS["linkly_top_repos"]["date_field"] == "pushed_at" and tab.HEADERS["skills_sh_trending"]["date_field"] == "first_seen"


def test_what_each_ranking_puts_next_to_its_figures():
    assert tab._extras_parts("skills_sh_all_time", {"is_official": True, "repository": "vercel-labs/skills"}) == (["Oficial"], ["vercel-labs/skills"])
    assert tab._extras_parts("skills_sh_trending", {"is_official": False, "repository": ""}) == ([], [])
    assert tab._extras_parts("linkly_best_skills", {"platform": "ClawHub", "category": "design-media"}) == (["ClawHub"], ["design-media"])
    assert tab._extras_parts("linkly_top_repos", {"topics": ["rust", "cli", "agents", "mcp"], "skills_tracked": 55}) == (["rust", "cli", "agents"], ["55 skills"])
    assert tab._extras_parts("smithery_servers", {"verified": True, "by_smithery": True}) == (["Verificado", "Smithery"], [])
    assert tab._extras_parts("smithery_servers", {"verified": False, "by_smithery": False}) == ([], [])
    assert tab._extras_parts("mcpso_top_servers", {"score": 84}) == (["84"], [])
    assert tab._extras_parts("github_mcp_registry", {"language": "Python", "license": "MIT License", "version": "1.0.0"}) == (["Python"], ["MIT License", "v1.0.0"])
    assert tab._extras_parts("artifacta_top_servers", {"npm_package": "chrome-devtools-mcp"}) == (["npm"], ["chrome-devtools-mcp"])
    assert tab._extras_parts("artifacta_top_servers", {"npm_package": ""}) == ([], [])
    # The second line under a name, where a registry name tells two servers of one repository apart
    assert tab._subtitle("github_mcp_registry", {"registry_name": "io.github.microsoft/mcp"}) == "io.github.microsoft/mcp"
    assert tab._subtitle("smithery_servers", {"qualified_name": "brave"}) == "brave"
    assert tab._subtitle("skills_sh_trending", {"skill_id": "x"}) == ""


def test_the_list_shows_the_columns_in_order_with_a_star_a_link_and_the_nuevo_date(rankings):
    items = tab.get_rankings()["artifacta_top_servers"][:2]
    table = tab._results("artifacta_top_servers", items, "", "list")
    rows = [node for node in _walk(table) if isinstance(node, html.Tr)]
    headers = [th.children for th in _walk(rows[0]) if isinstance(th, html.Th)]

    assert headers == ["", "Nombre", "Autor", "Descripción", "Puntuación", "Último push", "Paquete"]
    assert [getattr(row, "data-kg-date", None) for row in rows[1:]] == [garden._kg_date_iso(item) for item in items]
    assert [star.children for star in _buttons(table)] == ["☆", "☆"]
    (link,) = [node for node in _walk(table) if isinstance(node, html.A) and "Artifact 000" in str(node.children)]
    assert link.href == "https://example.com/Artifact/000" and link.target == "_blank"
    shown = _texts(table)
    assert "owner-0" in shown and "io.github.owner-0/repo" in shown and "96,3" in shown and "2026-11-29" in shown  # author, registry name, score, last push
    assert "—" in shown and "npm" in shown and "pkg" in shown  # no package on the first row, one on the second
    smithery_headers = [th.children for th in _walk(_tables(tab._results("smithery_servers", tab.get_rankings()["smithery_servers"][5:6], "", "list"))[0]) if isinstance(th, html.Th)]
    assert smithery_headers == ["", "Nombre", "Autor", "Descripción", "Usos", "Registrado", "Etiquetas"]
    # skills.sh gives no description: no column of dashes, and the cells that stay on one line have their header on one line too
    skills_table = tab._results("skills_sh_trending", tab.get_rankings()["skills_sh_trending"][:1], "", "list")
    assert [th.children for th in _walk(skills_table) if isinstance(th, html.Th)] == ["", "Nombre", "Autor", "Instalaciones 24 h", "Visto por primera vez", "Repositorio"]
    assert [getattr(th, "className", None) for th in _walk(skills_table) if isinstance(th, html.Th)] == [None, None, "text-nowrap", "text-nowrap", "text-nowrap", None]
    assert "—" not in _texts(tab._results("skills_sh_trending", tab.get_rankings()["skills_sh_trending"][:1], "", "cards"))  # no empty line in a card either


def test_a_search_term_is_highlighted_in_the_name_the_author_and_the_description(rankings):
    table = tab._results("smithery_servers", tab.get_rankings()["smithery_servers"][1:2], "server", "list")

    flat = _flat(table)  # the highlight splits the text into segments
    assert "Server 001" in flat and "owner-1/server-1" in flat
    marks = [node for node in _walk(table) if isinstance(node, html.Mark)]
    assert [mark.children for mark in marks] == ["Server", "server", "Server", "server"]  # title, registry name, and twice in the description


def test_the_cards_show_the_same_page_than_the_list(rankings):
    items = tab.get_rankings()["linkly_top_repos"]
    cards = tab._results("linkly_top_repos", items, "", "cards")

    assert len([node for node in _walk(cards) if isinstance(node, dbc.Card)]) == 2
    assert [getattr(col.children, "data-kg-date", None) for col in cards.children] == [garden._kg_date_iso(item) for item in items]
    shown = _texts(cards)
    assert "Repo 000" in shown and "300.000" in shown and "+800 en 24 h" in shown and "Último push: 2026-11-30" in shown and "rust" in shown
    assert [star.children for star in _buttons(cards)] == ["☆", "☆"]


def test_an_item_without_an_address_is_shown_as_text(rankings):
    item = {**tab.get_rankings()["linkly_best_skills"][0], "url": ""}

    table = tab._results("linkly_best_skills", [item], "", "list")

    assert [node for node in _walk(table) if isinstance(node, html.A)] == [] and "Best 000" in _texts(table)


def test_a_description_is_shown_as_plain_text_cut_short():
    cell = tab._description({"description": 'Bring your own token from the [Brave Search API dashboard](https://example.com/token).\n<img src="x"> Reads <b>PDF</b> files.'}, "")

    assert _texts(cell) == "Bring your own token from the Brave Search API dashboard. Reads PDF files."  # on one line, the image gone
    assert tab._description({"description": ""}, "") == "—"
    assert _texts(tab._description({"description": "x" * 400}, "")) == "x" * tab.DESCRIPTION_MAX_CHARS + "…"


# ---------------------------------------------------------------------------
# Layout: a shell per source, nothing of the records
# ---------------------------------------------------------------------------


def test_the_layout_holds_a_shell_per_source_and_neither_record_nor_table(rankings):
    layout = tab.render_skills_mcp_tab()

    assert _tables(layout) == []
    assert "Skill 004" not in _texts(layout) and "Best 119" not in _texts(layout)
    for source in SOURCES:
        sid = SID[source]
        assert _by_id(layout, f"{sid}-page")[0].data is None  # empty until the page is first built
        assert _by_id(layout, f"{sid}-activate")[0].data == 0
        assert _texts(_by_id(layout, f"{sid}-results")[0]) == ""  # empty until its controller fills it: the spinner of the zone says the rest (T-521)
        assert _by_id(layout, f"{sid}-view")[0].data == "list"
    # A source whose ETL has not written yet keeps its subtab: it is configured, so it will have data one day.
    bar = _by_id(layout, TAB_BAR)[0]
    assert [subtab.tab_id for subtab in bar.children] == [TAB_ID[source] for source in SOURCES]
    assert [subtab.label for subtab in bar.children] == ["skills.sh", "Linkly", "Smithery", "mcp.so", "GitHub MCP", "Artifacta"]
    assert bar.active_tab == TAB_ID["skills_sh"]  # the first one is the one in view, so the one built on opening
    assert "Skills & MCPs" in _texts(layout)


def test_the_sources_with_several_rankings_get_buttons_and_a_store_and_the_others_none(rankings):
    layout = tab.render_skills_mcp_tab()

    skills, linkly = SID["skills_sh"], SID["linkly"]
    assert [(button.id, button.children) for button in _by_id(layout, f"{skills}-ranking-hot") + _by_id(layout, f"{skills}-ranking-trending") + _by_id(layout, f"{skills}-ranking-all_time")] == [
        (f"{skills}-ranking-hot", "Calientes"),
        (f"{skills}-ranking-trending", "Tendencia 24 h"),
        (f"{skills}-ranking-all_time", "Histórico"),
    ]
    assert _by_id(layout, f"{skills}-ranking-trending")[0].color == "primary" and _by_id(layout, f"{skills}-ranking-hot")[0].color == "secondary"
    assert _by_id(layout, f"{skills}-ranking")[0].data == "trending"  # the first ranking is the one on screen
    assert [button.children for button in _by_id(layout, f"{linkly}-ranking-best_100") + _by_id(layout, f"{linkly}-ranking-top_repos")] == ["Mejores skills", "Repos de skills"]
    assert _by_id(layout, f"{linkly}-ranking")[0].data == "best_100"
    for source in ("smithery", "mcpso", "github_mcp", "artifacta"):
        assert not [ident for ident in _ids(layout) if ident.startswith(f"{SID[source]}-ranking")]


def test_search_boxes_wait_for_a_pause_in_typing_and_name_their_source(rankings):
    boxes = [node for node in _walk(tab.render_skills_mcp_tab()) if isinstance(node, dbc.Input) and str(getattr(node, "id", "")).startswith("skills-mcp-search-")]

    assert len(boxes) == 6
    assert {box.debounce for box in boxes} == {tab.SEARCH_DEBOUNCE_MS}
    assert [box.placeholder for box in boxes] == [f"Buscar en {label}…" for label in ("skills.sh", "Linkly", "Smithery", "mcp.so", "GitHub MCP", "Artifacta")]


def test_the_tab_carries_the_star_plumbing_and_the_view_toggle(rankings):
    layout = tab.render_skills_mcp_tab()

    assert len(_by_id(layout, tab.SAVE_REQUEST_ID)) == 1
    (outcome,) = _by_id(layout, tab.SAVE_OUTCOME_ID)
    assert outcome.hidden is True and "wt-save-outcome" in outcome.className  # what kg_state.js looks for
    for source in SOURCES:
        (toggle,) = _by_id(layout, f"{SID[source]}-view-toggle")
        assert toggle.children == "▦ Tarjetas"  # what a click switches to


def test_the_size_of_the_layout_does_not_follow_the_size_of_the_files(tmp_path, monkeypatch):
    def layout_bytes(count: int) -> int:
        path = tmp_path / "skills_sh_trending_latest.json"
        _write(path, _records(count, "skills_sh_trending", "Skill"))
        monkeypatch.setattr(tab, "SKILLS_MCP_SOURCES_CONFIG", {"skills_sh_trending": {"path": str(path), "name": "skills.sh Trending"}})
        tab._cache.invalidate()
        return len(_app().server.test_client().get("/_dash-layout").data)

    small, large = layout_bytes(5), layout_bytes(5000)

    assert small == large
    assert large < 60_000  # one page of 50 rows is about 85,000 bytes: no table is in there
    tab._cache.invalidate()


def test_every_input_and_output_of_every_callback_is_in_the_layout(rankings):
    """Dash refuses to fire a callback whose Input or Output is not in the page, and ``suppress_callback_exceptions`` keeps it silent."""
    layout = tab.render_skills_mcp_tab()
    app = _app()
    in_page = _ids(layout)
    mine = [cb for cb in app._callback_list if any(str(spec.get("id", "")).startswith(("skills-mcp-", TAB_BAR)) for spec in cb["inputs"] + cb["state"] + _outputs_of(cb))]

    assert {cb["inputs"][0]["id"] for cb in mine if not cb["clientside_function"] and "-results.children" in cb["output"]} == set(SID.values())  # one controller per source, file or not
    assert len([cb for cb in mine if cb["clientside_function"]]) == 1  # the prune (T-250), and nothing else runs in the browser
    for cb in mine:
        for spec in cb["inputs"] + cb["state"] + _outputs_of(cb):
            assert spec["id"] in in_page, (cb["output"], spec)
    for source in SOURCES:
        sid = SID[source]
        # Hidden while a ranking fits on one page, never absent: the controller listens to both buttons, and Dash
        # refuses to fire a callback whose Input is not in the page.
        assert [button.id for button in _walk(_by_id(layout, f"{sid}-pager")[0]) if isinstance(button, dbc.Button)] == [f"{sid}-prev", f"{sid}-next"]


def test_the_pager_is_built_always_and_stays_outside_the_results(rankings):
    """The prune empties the results of a subtab left and nothing else (T-250): the pager it shares its controls with belongs to the shell."""
    layout = tab.render_skills_mcp_tab()
    for source in SOURCES:
        sid = SID[source]
        results = _by_id(layout, f"{sid}-results")[0]
        # The results sit in the loading zone of their spinner (T-521): the shell is what holds that zone among its children.
        (shell,) = [node for node in _walk(layout) if isinstance(getattr(node, "children", None), (list, tuple)) and any(isinstance(child, dcc.Loading) and child.children is results for child in node.children)]
        assert _by_id(layout, f"{sid}-pager")[0] in shell.children  # a sibling of the results, never inside them
        assert not [node for node in _walk(results) if getattr(node, "id", None) in (f"{sid}-prev", f"{sid}-next", f"{sid}-pager", sid, f"{sid}-view-toggle")]


# ---------------------------------------------------------------------------
# Wiring: a dispatcher and a prune on the bar, idle until its subtab is opened
# ---------------------------------------------------------------------------


def test_the_dispatcher_and_the_prune_are_the_only_listeners_of_the_subtab_bar(rankings):
    listening = [cb for cb in _app()._callback_list if {"id": TAB_BAR, "property": "active_tab"} in cb["inputs"]]

    assert len(listening) == 2  # the dispatcher, and the prune that drops the table of the subtab left (T-250)
    (dispatcher,) = [cb for cb in listening if not cb["clientside_function"]]
    assert [output["id"] for output in _outputs_of(dispatcher)] == [f"{SID[source]}-activate" for source in SOURCES]
    assert dispatcher["prevent_initial_call"] is False  # it also runs when the tab first renders, to open the subtab in view


def test_the_prune_empties_the_results_of_every_subtab_but_the_open_one(rankings):
    """Leaving a subtab drops its table from the page (T-250), as in the garden (T-168): one clientside callback over the results container of every subtab, so a switch costs no more than the dispatcher and the controller of the subtab opened."""
    app = _app()
    (prune,) = [cb for cb in app._callback_list if cb["clientside_function"]]

    assert [spec["id"] for spec in prune["inputs"]] == [TAB_BAR] and prune["state"] == []  # it reads no table: the answer would carry them all
    assert [(output["id"], output["property"]) for output in _outputs_of(prune)] == [(f"{SID[source]}-results", "children") for source in SOURCES]  # one per subtab, in the order of the bar
    assert prune["prevent_initial_call"] is True  # idle on insertion: the tab opens with one subtab, nothing to drop
    # Every output is a second writer of what a controller writes: Dash takes a duplicate only with allow_duplicate=True, and that only with prevent_initial_call=True
    # (register_clientside_callback would have raised DuplicateCallback otherwise).
    assert prune["output"].count("@") == len(SOURCES)
    for source in SOURCES:
        writers = [cb for cb in app._callback_list if f"{SID[source]}-results.children" in cb["output"]]
        assert len(writers) == 2 and sum(bool(cb["clientside_function"]) for cb in writers) == 1  # its controller builds the page, the prune drops it

    # Its function names every subtab in the order of its outputs, and keeps the open one.
    (script,) = app._inline_scripts
    assert json.dumps([TAB_ID[source] for source in SOURCES]) in script
    assert "return tabId === activeTab ? window.dash_clientside.no_update : [];" in script


def test_activation_marks_the_open_subtab_every_time_it_opens():
    no = dash.no_update

    assert tab._activation(TAB_ID["skills_sh"]) == (1, no, no, no, no, no)
    assert tab._activation(TAB_ID["artifacta"]) == (no, no, no, no, no, 1)
    # Opened again: marked again, whatever its store holds already. The table it had was dropped when it was left, and
    # only that mark makes its controller build it once more (T-250).
    assert tab._activation(TAB_ID["skills_sh"], (1, 1, None, None, None, None)) == (1, no, no, no, no, no)
    assert tab._activation(TAB_ID["artifacta"], (1, None, None, None, None, 1)) == (no, no, no, no, no, 1)
    assert tab._activation("tab-of-another-bar", (1, 1, 1, 1, 1, 1)) == (no, no, no, no, no, no)  # the others keep their store


def test_the_trigger_rule_of_a_controller():
    sid, activate = SID["smithery"], f"{SID['smithery']}-activate"
    buttons = _ranking_buttons("smithery")

    assert tab._trigger(sid, 0, None, sid, buttons) is None  # not opened yet: nothing builds it
    assert tab._trigger(activate, 1, None, sid, buttons) == activate  # first build: the page store is empty, so page 1
    assert tab._trigger(activate, 1, 2, sid, buttons) == activate  # opened again: the page it was left in (T-250)
    # The activation keeps the page of the store where there is one, starts at 1 where there is none, and never runs past the last page
    assert (tab._target_page(activate, sid, buttons, None, 3), tab._target_page(activate, sid, buttons, 2, 3), tab._target_page(activate, sid, buttons, 4, 2)) == (1, 2, 2)
    assert tab._target_page(sid, sid, buttons, 2, 3) == 1  # a search term, on the other hand, starts over
    for own in (sid, f"{sid}-clear", f"{sid}-prev", f"{sid}-next"):
        assert tab._trigger(own, 1, 2, sid, buttons) == own
    assert tab._trigger(SID["mcpso"], 1, 2, sid, buttons) is None  # another subtab's control


def test_opening_the_tab_builds_the_first_subtab_and_only_that_one(rankings):
    app = _app()
    sid = SID["skills_sh"]

    assert _open(app, TAB_ID["skills_sh"]) == {f"{sid}-activate.data": 1}

    built = _fire(app, "skills_sh", activate=1, changed=f"{sid}-activate.data")
    assert _json_rows(built[f"{sid}-results.children"]) == 5
    shown = _json_text(built[f"{sid}-results.children"])
    assert "Skill 004" in shown and "owner-4" in shown and "Instalaciones 24 h" in shown and "Visto por primera vez" in shown
    assert f"Actualizado: {(NOW - timedelta(hours=1)):%Y-%m-%d %H:%M} UTC · 5 elementos" in shown and "Instalaciones de las últimas 24 horas." in shown
    assert "no se actualiza" not in shown  # read an hour ago
    assert built[f"{sid}-page.data"] == 1 and built[f"{sid}-view.data"] == "list" and built[f"{sid}-view-toggle.children"] == "▦ Tarjetas"
    assert built[f"{sid}-ranking.data"] == "trending" and built[f"{sid}-ranking-trending.color"] == "primary" and built[f"{sid}-ranking-hot.color"] == "secondary"
    assert _json_prop(built[f"{sid}-pager.children"], "hidden") is True  # five items fit on one page

    # The other shells arrive in the same response as what their controllers write, and the dispatcher left their
    # stores alone; shown its new components, a controller has nothing to do.
    assert _fire(app, "linkly") == {}


def test_a_subtab_is_built_when_first_opened_and_again_when_reopened(rankings):
    app = _app()
    _build(app, "skills_sh")
    sid = SID["linkly"]

    assert _open(app, TAB_ID["linkly"]) == {f"{sid}-activate.data": 1}  # skills.sh's store is left alone

    first = _fire(app, "linkly", activate=1, changed=f"{sid}-activate.data")
    assert _json_rows(first[f"{sid}-results.children"]) == tab.MAX_ITEMS_PER_TAB
    shown = _json_text(first[f"{sid}-results.children"])
    assert "Best 000" in shown and "Best 049" in shown and "Best 050" not in shown  # the file's order, from its first record
    assert "Fuente: Best Skills by Linkly AI · CC BY 4.0" in _json_text(first[f"{sid}-results.children"], join="")  # the licence of the list asks for the credit
    (credit,) = [node for node in _json_all(first[f"{sid}-results.children"]) if node.get("type") == "A" and node["props"].get("href") == "https://github.com/LinklyAI/best-skills"]
    assert _json_text(credit) == "Best Skills by Linkly AI"
    assert [
        node for node in _json_all(first[f"{sid}-results.children"]) if node.get("type") == "A" and node["props"].get("href") == "https://creativecommons.org/licenses/by/4.0/"
    ]  # and names the licence, linked
    assert _json_text(first[f"{sid}-pager.children"]) == "← Anterior Se muestran 50 de 120 · Página 1 de 3 Siguiente →"
    assert _json_prop(first[f"{sid}-pager.children"], "hidden") is None  # shown: three pages to walk
    # On a phone both buttons share the first line and the count goes under them (three stacked lines cost 125 px at
    # 390 px); from the small breakpoint up the count sits between the buttons. The DOM keeps its order, the one the
    # text above reads in.
    pager = list(_json_all(first[f"{sid}-pager.children"]))
    (count,) = [node for node in pager if node.get("type") == "Span" and "Se muestran" in _json_text(node)]
    assert count["props"]["className"] == "align-middle small text-muted order-last order-sm-0"
    assert [(node["props"]["id"], node["props"]["className"]) for node in pager if node.get("type") == "Button"] == [(f"{sid}-prev", "text-nowrap"), (f"{sid}-next", "text-nowrap order-sm-last")]

    # Back to a subtab whose table the prune dropped (T-250): the dispatcher marks it again, whatever its stores hold,
    # and its controller builds the page again — here the first, in the ranking and the view its stores kept.
    stores = [(SID["skills_sh"], 1), (SID["linkly"], 1)] + [(SID[source], None) for source in ("smithery", "mcpso", "github_mcp", "artifacta")]
    assert _open(app, TAB_ID["skills_sh"], stores) == {f"{SID['skills_sh']}-activate.data": 1}
    again = _fire(app, "skills_sh", page=1, ranking="trending", activate=1, changed=f"{SID['skills_sh']}-activate.data")
    assert _json_rows(again[f"{SID['skills_sh']}-results.children"]) == 5 and "Skill 000" in _json_text(again[f"{SID['skills_sh']}-results.children"])
    assert again[f"{SID['skills_sh']}-page.data"] == 1 and again[f"{SID['skills_sh']}-view.data"] == "list"
    assert again[f"{SID['skills_sh']}-ranking.data"] == "trending" and again[f"{SID['skills_sh']}-ranking-trending.color"] == "primary"


def test_a_subtab_opened_again_comes_back_at_its_page_view_ranking_and_search(rankings):
    app = _app()
    # Linkly: second page of three, as cards, with a search term in its box.
    _build(app, "linkly")
    _fire(app, "linkly", page=1, activate=1, clicks=(None, 1), changed=f"{SID['linkly']}-next.n_clicks")
    _fire(app, "linkly", page=2, activate=1, view="list", view_clicks=1, changed=f"{SID['linkly']}-view-toggle.n_clicks")
    _fire(app, "linkly", term="Best 11", page=2, view="cards", changed=f"{SID['linkly']}.value")  # ten skills: one page again
    # Left for Smithery…
    _build(app, "smithery")
    # …and opened again: the dispatcher marks it, and its controller builds what its box and its stores still hold.
    stores = [(SID["skills_sh"], None), (SID["linkly"], 1), (SID["smithery"], 1), (SID["mcpso"], None), (SID["github_mcp"], None), (SID["artifacta"], None)]
    assert _open(app, TAB_ID["linkly"], stores) == {f"{SID['linkly']}-activate.data": 1}
    again = _fire(app, "linkly", term="Best 11", page=1, view="cards", ranking="best_100", activate=1, changed=f"{SID['linkly']}-activate.data")
    results = again[f"{SID['linkly']}-results.children"]
    flat = _json_flat(results)  # the highlight splits a title into segments
    assert _json_types(results).count("Card") == 10 and "Best 119" in flat and "Best 000" not in flat
    assert "🔎 10 resultados en Linkly · Mejores skills para 'Best 11'" in _json_text(results)
    assert again[f"{SID['linkly']}-view.data"] == "cards" and again[f"{SID['linkly']}-view-toggle.children"] == "☰ Lista"
    assert _json_text(again[f"{SID['linkly']}-pager.children"]) == "← Anterior Se muestran 10 de 10 · Página 1 de 1 Siguiente →"

    # skills.sh: left on Calientes, the ranking on screen when it comes back, its button filled.
    _build(app, "skills_sh")
    hot = f"{SID['skills_sh']}-ranking-hot"
    _fire(app, "skills_sh", page=1, activate=1, ranking="trending", ranking_clicks=(None, 1, None), changed=f"{hot}.n_clicks")
    _build(app, "mcpso")
    assert _open(app, TAB_ID["skills_sh"]) == {f"{SID['skills_sh']}-activate.data": 1}
    hot_again = _fire(app, "skills_sh", page=1, ranking="hot", activate=1, changed=f"{SID['skills_sh']}-activate.data")
    hot_text = _json_text(hot_again[f"{SID['skills_sh']}-results.children"])
    assert _json_rows(hot_again[f"{SID['skills_sh']}-results.children"]) == 3 and "Instalaciones 1 h" in hot_text and "Skill 000" not in hot_text
    assert hot_again[f"{SID['skills_sh']}-ranking.data"] == "hot" and hot_again[f"{hot}.color"] == "primary" and hot_again[f"{SID['skills_sh']}-ranking-trending.color"] == "secondary"


def test_the_star_toggle_keeps_working_after_the_page_is_built_again(rankings, saved_file):
    """The stars are inside the results the prune empties, and come back with the next build: a star of the open subtab saves and unsaves after a rebuild too."""
    app = _app()
    sid = SID["skills_sh"]
    built = _build(app, "skills_sh")
    (star, *_) = [node for node in _json_all(built[f"{sid}-results.children"]) if node.get("type") == "Button" and "data-kg-hash" in node["props"]]
    h = star["props"]["data-kg-hash"]
    outcome = _callback(app, f"{tab.SAVE_OUTCOME_ID}.children")

    def click(n):
        return _post(app, outcome, [_entry(tab.SAVE_REQUEST_ID, "data", {"hash": h, "n": n})], [f"{tab.SAVE_REQUEST_ID}.data"])

    assert click(1) == {f"{tab.SAVE_OUTCOME_ID}.children": f"1|{h}|1"} and len(json.loads(saved_file.read_text(encoding="utf-8"))) == 1

    # Left for Linkly and opened again: the page is built once more, and its rows say what is saved.
    _build(app, "linkly")
    assert _open(app, TAB_ID["skills_sh"]) == {f"{sid}-activate.data": 1}
    again = _fire(app, "skills_sh", page=1, ranking="trending", activate=1, changed=f"{sid}-activate.data")
    stars = {node["props"]["data-kg-hash"]: (node["props"]["children"], node["props"].get("data-kg-saved")) for node in _json_all(again[f"{sid}-results.children"]) if node.get("type") == "Button" and "data-kg-hash" in node["props"]}
    assert stars[h] == ("★", "1") and sum(state == "0" for _, state in stars.values()) == 4  # the four others were never saved

    assert click(2) == {f"{tab.SAVE_OUTCOME_ID}.children": f"2|{h}|0"} and json.loads(saved_file.read_text(encoding="utf-8")) == []  # and it unsaves


def test_prev_and_next_move_one_page_and_a_new_search_starts_over(rankings):
    app = _app()
    _build(app, "linkly")
    sid = SID["linkly"]

    second = _fire(app, "linkly", page=1, activate=1, clicks=(None, 1), changed=f"{sid}-next.n_clicks")
    assert second[f"{sid}-page.data"] == 2
    assert "Best 050" in _json_text(second[f"{sid}-results.children"]) and "Best 099" in _json_text(second[f"{sid}-results.children"]) and "Best 049" not in _json_text(second[f"{sid}-results.children"])
    assert _json_text(second[f"{sid}-pager.children"]) == "← Anterior Se muestran 50 de 120 · Página 2 de 3 Siguiente →"

    third = _fire(app, "linkly", page=2, activate=1, clicks=(1, 2), changed=f"{sid}-next.n_clicks")
    assert third[f"{sid}-page.data"] == 3 and _json_text(third[f"{sid}-pager.children"]) == "← Anterior Se muestran 20 de 120 · Página 3 de 3 Siguiente →"
    assert "Best 119" in _json_text(third[f"{sid}-results.children"])
    beyond = _fire(app, "linkly", page=3, activate=1, clicks=(1, 3), changed=f"{sid}-next.n_clicks")
    assert beyond[f"{sid}-page.data"] == 3  # clamped at the last page
    back = _fire(app, "linkly", page=3, activate=1, clicks=(2, 3), changed=f"{sid}-prev.n_clicks")
    assert back[f"{sid}-page.data"] == 2

    searched = _fire(app, "linkly", term="Best 11", page=2, activate=1, changed=f"{sid}.value")
    assert searched[f"{sid}-page.data"] == 1  # a new search starts over
    results = searched[f"{sid}-results.children"]
    assert "🔎 10 resultados en Linkly · Mejores skills para 'Best 11'" in _json_text(results)
    flat = _json_flat(results)  # the highlight splits a title into segments
    assert "Best 119" in flat and "Best 110" in flat and "Best 109" not in flat
    assert _json_types(results).count("Mark") >= 10
    assert _json_prop(searched[f"{sid}-pager.children"], "hidden") is True  # ten results fit on one page


def test_the_search_covers_the_author_the_description_and_the_registry_name(rankings):
    app = _app()
    _build(app, "artifacta")
    sid = SID["artifacta"]

    def shown(term: str) -> str:
        """What the subtab shows after a search for ``term``."""
        return _json_text(_fire(app, "artifacta", term=term, page=1, activate=1, changed=f"{sid}.value")[f"{sid}-results.children"])

    author = shown("owner-2")
    assert "Artifact 002" in author and "Artifact 001" not in author and "🔎 1 resultados en Artifacta para 'owner-2'" in author
    assert "Artifact 003" in shown("number 003") and "Artifact 002" not in shown("number 003")  # the description
    assert "Artifact 001" in shown("io.github.owner-1") and "Artifact 000" not in shown("io.github.owner-1")  # the registry name, under the title
    assert _fire(app, "artifacta", activate=1) == {}  # a controller woken with no change stays idle


def test_a_search_that_matches_nothing_and_a_ranking_without_data_say_so(rankings):
    app = _app()
    _build(app, "skills_sh")
    sid = SID["skills_sh"]

    missed = _fire(app, "skills_sh", term="zzz-no-match", page=1, activate=1, changed=f"{sid}.value")
    assert _json_rows(missed[f"{sid}-results.children"]) == 0
    assert "Ningún elemento de skills.sh · Tendencia 24 h coincide con 'zzz-no-match'." in _json_text(missed[f"{sid}-results.children"])

    empty = _build(app, "mcpso")
    assert "Sin datos de mcp.so todavía." in _json_text(empty[f"{SID['mcpso']}-results.children"])  # an empty file
    assert "Sin elementos." in _json_text(empty[f"{SID['mcpso']}-pager.children"])
    missing = _build(app, "github_mcp")  # no file at all
    assert "Sin datos de GitHub MCP todavía." in _json_text(missing[f"{SID['github_mcp']}-results.children"])
    assert _json_rows(missing[f"{SID['github_mcp']}-results.children"]) == 0


def test_the_clear_button_empties_the_search_box(rankings):
    app = _app()
    sid = SID["smithery"]
    callback = next(cb for cb in app._callback_list if cb["output"].startswith(f"{sid}.value@"))

    assert _post(app, callback, [_entry(f"{sid}-clear", "n_clicks", None)], [f"{sid}-clear.n_clicks"]) == {}  # inserted, not clicked
    assert _post(app, callback, [_entry(f"{sid}-clear", "n_clicks", 1)], [f"{sid}-clear.n_clicks"]) == {f"{sid}.value": ""}


def test_the_pager_counts_every_record_even_those_that_share_an_address(rankings):
    app = _app()
    built = _build(app, "smithery")
    sid = SID["smithery"]

    assert _json_rows(built[f"{sid}-results.children"]) == tab.MAX_ITEMS_PER_TAB
    assert _json_text(built[f"{sid}-pager.children"]) == "← Anterior Se muestran 50 de 100 · Página 1 de 2 Siguiente →"
    assert "100 elementos" in _json_text(built[f"{sid}-results.children"])


# ---------------------------------------------------------------------------
# The rankings of a source: buttons, store and colors
# ---------------------------------------------------------------------------


def test_a_ranking_switch_rebuilds_from_the_first_page_and_fills_its_button(rankings):
    app = _app()
    _build(app, "skills_sh")
    sid = SID["skills_sh"]
    hot, all_time = f"{sid}-ranking-hot", f"{sid}-ranking-all_time"

    switched = _fire(app, "skills_sh", page=1, activate=1, ranking="trending", ranking_clicks=(None, 1, None), changed=f"{hot}.n_clicks")
    assert switched[f"{sid}-ranking.data"] == "hot" and switched[f"{sid}-ranking-trending.color"] == "secondary" and switched[f"{hot}.color"] == "primary" and switched[f"{all_time}.color"] == "secondary"
    assert _json_rows(switched[f"{sid}-results.children"]) == 3 and "Hot 002" in _json_text(switched[f"{sid}-results.children"]) and "Skill 000" not in _json_text(switched[f"{sid}-results.children"])
    # What skills.sh itself says of Hot: "compare the last hour to the same hour yesterday" (the live figures agree:
    # 1.965 installs on Hot against 45.210 over 24 h for the same skill). Trending is the site's "Trending (24h)".
    switched_text = _json_text(switched[f"{sid}-results.children"])
    assert "Instalaciones 1 h" in switched_text and "Instalaciones de la última hora frente a la misma hora de ayer." in switched_text and "+52 vs ayer" in switched_text
    assert "hoy" not in switched_text
    assert switched[f"{sid}-page.data"] == 1

    # The ranking on screen, clicked again: the rows are the right ones already
    assert _fire(app, "skills_sh", page=1, activate=1, ranking="hot", ranking_clicks=(None, 2, None), changed=f"{hot}.n_clicks") == {}
    # A button Dash inserted or rendered again, not one anybody clicked
    assert _fire(app, "skills_sh", page=1, activate=1, ranking="hot", ranking_clicks=(None, None, None), changed=f"{hot}.n_clicks") == {}
    # The other controls keep the ranking on screen
    kept = _fire(app, "skills_sh", page=1, activate=1, ranking="hot", term="Hot", changed=f"{sid}.value")
    kept_text = _json_flat(kept[f"{sid}-results.children"])  # the highlight splits a title into segments
    assert kept[f"{sid}-ranking.data"] == "hot" and "Hot 001" in kept_text and "Skill 000" not in kept_text

    empty = _fire(app, "skills_sh", page=1, activate=1, ranking="hot", ranking_clicks=(None, 2, 1), changed=f"{all_time}.n_clicks")
    assert "Sin datos de skills.sh · Histórico todavía." in _json_text(empty[f"{sid}-results.children"])

    _build(app, "linkly")
    repos = _fire(app, "linkly", page=1, activate=1, ranking="best_100", ranking_clicks=(None, 1), changed=f"{SID['linkly']}-ranking-top_repos.n_clicks")
    assert repos[f"{SID['linkly']}-ranking.data"] == "top_repos" and _json_rows(repos[f"{SID['linkly']}-results.children"]) == 2
    assert "Repos de skills" not in _json_text(repos[f"{SID['linkly']}-results.children"])  # the button is not in the results
    assert "Estrellas" in _json_text(repos[f"{SID['linkly']}-results.children"]) and "Último push" in _json_text(repos[f"{SID['linkly']}-results.children"])
    assert "Best Skills by Linkly AI" in _json_text(repos[f"{SID['linkly']}-results.children"])  # both lists are Linkly's


def test_a_ranking_that_stopped_updating_says_so_above_its_rows(rankings):
    path = Path(rankings["skills_sh_trending"]["path"])
    _write(path, _records(5, "skills_sh_trending", "Old", hours_ago=30))
    tab._cache.invalidate()
    app = _app()

    built = _build(app, "skills_sh")

    shown = _json_text(built[f"{SID['skills_sh']}-results.children"])
    assert f"⚠ skills.sh · Tendencia 24 h no se actualiza desde el {(NOW - timedelta(hours=30)):%Y-%m-%d %H:%M} UTC" in shown
    assert "la última lista buena" in shown
    assert _json_rows(built[f"{SID['skills_sh']}-results.children"]) == 5  # the old rows are still listed
    tab._cache.invalidate()


# ---------------------------------------------------------------------------
# List and cards
# ---------------------------------------------------------------------------


def test_the_view_toggle_switches_to_cards_and_back_and_the_view_stays(rankings):
    app = _app()
    _build(app, "skills_sh")
    sid, toggle = SID["skills_sh"], f"{SID['skills_sh']}-view-toggle"

    cards = _fire(app, "skills_sh", page=1, activate=1, view_clicks=1, changed=f"{toggle}.n_clicks")
    types = _json_types(cards[f"{sid}-results.children"])
    assert types.count("Card") == 5 and "Table" not in types and "Skill 004" in _json_text(cards[f"{sid}-results.children"])
    assert cards[f"{sid}-view.data"] == "cards" and cards[f"{toggle}.children"] == "☰ Lista"  # what the next click switches to

    back = _fire(app, "skills_sh", page=1, activate=1, view="cards", view_clicks=2, changed=f"{toggle}.n_clicks")
    assert _json_rows(back[f"{sid}-results.children"]) == 5 and back[f"{sid}-view.data"] == "list" and back[f"{toggle}.children"] == "▦ Tarjetas"
    assert _fire(app, "skills_sh", page=1, activate=1, view="list", view_clicks=None, changed=f"{toggle}.n_clicks") == {}  # inserted, not clicked

    # Every other control keeps the view on screen
    searched = _fire(app, "skills_sh", page=1, activate=1, view="cards", term="Skill", view_clicks=2, changed=f"{sid}.value")
    assert searched[f"{sid}-view.data"] == "cards" and _json_types(searched[f"{sid}-results.children"]).count("Card") == 5


# ---------------------------------------------------------------------------
# The star
# ---------------------------------------------------------------------------


def test_a_star_click_is_persisted_and_answered_with_the_state_on_disk(rankings, saved_file):
    item = tab.get_rankings()["skills_sh_trending"][0]
    (star,) = _buttons(tab._results("skills_sh_trending", [item], "", "list"))
    h = getattr(star, "data-kg-hash")

    assert getattr(star, "data-kg-store") == tab.SAVE_REQUEST_ID and getattr(star, "data-kg-saved") == "0"
    assert saved_items.SAVE_CANDIDATES[h]["tab"] == "skills_mcp"

    app = _app()
    outcome = _callback(app, f"{tab.SAVE_OUTCOME_ID}.children")

    def click(n):
        return _post(app, outcome, [_entry(tab.SAVE_REQUEST_ID, "data", {"hash": h, "n": n})], [f"{tab.SAVE_REQUEST_ID}.data"])

    assert click(1) == {f"{tab.SAVE_OUTCOME_ID}.children": f"1|{h}|1"}
    (record,) = json.loads(saved_file.read_text(encoding="utf-8"))
    assert (record["title"], record["tab"], record["url"]) == ("Skill 000", "skills_mcp", item["url"])  # the origin is written for the Guardados list

    (star_again,) = _buttons(tab._results("skills_sh_trending", [item], "", "cards"))
    assert (star_again.children, getattr(star_again, "data-kg-saved")) == ("★", "1")
    assert click(2) == {f"{tab.SAVE_OUTCOME_ID}.children": f"2|{h}|0"}  # unstar: the record is on disk now, so the lookup goes there
    assert json.loads(saved_file.read_text(encoding="utf-8")) == []


def test_an_unknown_star_changes_nothing_and_says_so(rankings, saved_file):
    app = _app()
    outcome = _callback(app, f"{tab.SAVE_OUTCOME_ID}.children")

    assert _post(app, outcome, [_entry(tab.SAVE_REQUEST_ID, "data", {"hash": "not-a-known-hash", "n": 1})], [f"{tab.SAVE_REQUEST_ID}.data"]) == {f"{tab.SAVE_OUTCOME_ID}.children": "1|not-a-known-hash|0"}
    assert not saved_file.exists()


def test_the_star_callback_reads_the_request_store_and_answers_in_the_outcome_element(rankings):
    listening = [cb for cb in _app()._callback_list if {"id": tab.SAVE_REQUEST_ID, "property": "data"} in cb["inputs"]]

    (entry,) = listening
    assert entry["output"] == f"{tab.SAVE_OUTCOME_ID}.children"
    assert entry["prevent_initial_call"] is True


def test_the_star_script_writes_the_store_a_star_names():
    js = (REPO_ROOT / "src" / "web" / "dashboard" / "assets" / "js" / "kg_state.js").read_text(encoding="utf-8")

    assert "data-kg-store" in js and "wt-save-outcome" in js
    assert tab.SAVE_REQUEST_ID not in js and tab.SAVE_OUTCOME_ID not in js  # the garden's script knows nothing of this tab: the star and the outcome carry what it needs


# ---------------------------------------------------------------------------
# The config, the watcher and the other tabs
# ---------------------------------------------------------------------------


def test_every_ranking_file_is_the_ranking_of_one_subtab():
    keys = [key for source in tab.SKILLS_MCP_SOURCES for key in source["rankings"].values()]

    assert sorted(keys) == sorted(data_loader.SKILLS_MCP_SOURCES_CONFIG)  # one subtab per file, and no file without a subtab
    assert len(set(keys)) == len(keys)
    assert set(tab.HEADERS) == set(tab.NOTES) == set(keys)  # every file knows its columns and its note
    for key, config in data_loader.SKILLS_MCP_SOURCES_CONFIG.items():
        assert config["path"].replace("\\", "/").endswith(f"skills_mcp/{key}_latest.json"), config["path"]  # the ETLs write one file per key
    # The freshness watcher watches what the tab reads
    watched = {entry["path"].replace("\\", "/") for entry in data_freshness_watcher.SOURCE_FILES}
    assert {f"skills_mcp/{key}_latest.json" for key in keys} <= watched
    # skills.sh and Linkly are the sources with several rankings, and their buttons name them
    assert [source["source"] for source in tab.SKILLS_MCP_SOURCES if len(source["rankings"]) > 1] == ["skills_sh", "linkly"]


def test_the_linkly_entries_carry_the_credit_the_licence_asks_for():
    for key in ("linkly_best_skills", "linkly_top_repos"):
        entry = data_loader.SKILLS_MCP_SOURCES_CONFIG[key]

        assert entry["credit"] == "Best Skills by Linkly AI" and entry["credit_url"] == "https://github.com/LinklyAI/best-skills" and entry["license"] == "CC BY 4.0"
    assert all("credit" not in data_loader.SKILLS_MCP_SOURCES_CONFIG[key] for key in KEYS if not key.startswith("linkly"))


def test_no_component_id_is_shared_with_another_tab(rankings):
    """Only one main tab is in the page at a time, but two layouts with an id in common would trade callbacks the day that changes."""
    mine = _ids(tab.render_skills_mcp_tab())

    assert mine and all(ident.startswith("skills-mcp-") for ident in mine)
    assert not _ids(news_tab.render_news_tab()) & mine
    assert not _ids(feeds_tab.render_feeds_tab()) & mine
