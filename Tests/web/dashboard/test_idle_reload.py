"""A hidden, idle page reloads itself after a deploy (T-191); a page in front only says so (T-238).

A page keeps the layout and the callbacks it was loaded with. After a deploy, a tab left open asks for callbacks
that no longer exist and answers nothing until someone reloads it (T-175 made the server answer 204 and say so).
The page carries the build it was drawn from and the server serves the one it runs on. ``changelog_state.js`` does
two things with the difference: a page that is not in front and has been idle for a minute reloads, and a page in
front shows the notice «Hay una versión nueva · Recargar», which reloads once on a click and never by itself. What
the browser does with it is pinned by ``Tests/e2e/test_idle_reload_e2e.py`` and ``Tests/e2e/test_new_version_notice_e2e.py``;
these tests keep the two ends of it honest.
"""

from __future__ import annotations

import re
from pathlib import Path

from src.web.dashboard import app as dashboard_app

SCRIPT = Path(dashboard_app.__file__).parent / "assets" / "js" / "changelog_state.js"


def test_the_page_carries_the_build_the_server_serves():
    client = dashboard_app.server.test_client()
    page = client.get("/").get_data(as_text=True)

    served = client.get("/layout-build")
    assert served.status_code == 200 and served.is_json
    token = re.search(r'<meta name="wt-layout-build" content="([0-9a-f]{16})">', page).group(1)
    assert served.get_json() == {"build": token} == {"build": dashboard_app._LAYOUT_BUILD}


def test_the_token_follows_the_code_and_nothing_else(tmp_path, monkeypatch):
    """Cut from the content of every module, script and stylesheet under ``src/``: a deploy that changes none of them is no reason to reload a page."""
    root = tmp_path / "src"
    (root / "web").mkdir(parents=True)
    (root / "web" / "app.py").write_text("app = 1", encoding="utf-8")
    (root / "notes.txt").write_text("shipped, but not code", encoding="utf-8")
    monkeypatch.setattr(dashboard_app, "__file__", str(root / "web" / "app.py"))

    first = dashboard_app._code_fingerprint()
    assert dashboard_app._code_fingerprint() == first
    (root / "notes.txt").write_text("changed, and still not code", encoding="utf-8")
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "app.cpython-311.pyc").write_bytes(b"x")
    assert dashboard_app._code_fingerprint() == first
    (root / "web" / "app.js").write_text("console.log(1)", encoding="utf-8")
    with_script = dashboard_app._code_fingerprint()
    assert with_script != first
    (root / "web" / "app.py").write_text("app = 2", encoding="utf-8")
    assert dashboard_app._code_fingerprint() not in {first, with_script}


def test_the_script_reloads_only_a_page_that_is_not_in_front_and_idle():
    js = SCRIPT.read_text(encoding="utf-8")

    assert SCRIPT.is_file() and not re.search(dashboard_app.app.config.assets_ignore, "js/changelog_state.js")  # Dash serves it
    for needle in (
        'document.querySelector(\'meta[name="wt-layout-build"]\')',  # the build the page was drawn from
        'fetch("/layout-build"',  # and the one the server runs on
        "WT_IDLE_MS || 60000",  # a minute without a pointer, key, wheel or scroll
        'document.visibilityState === "hidden"',  # and only a page that is not in front
        'document.visibilityState !== "hidden") return;',  # a page in front stays out of the fifteen-second round
        "inFlight === 0",  # no Dash request on its way
        '!document.querySelector("._dash-loading")',  # no component loading
        'var LAST_KEY = "wt_idle_reload_at";',  # and at most once in ten minutes
        "sessionStorage.getItem(LAST_KEY)",
        "window.location.reload()",
    ):
        assert needle in js, needle


def test_the_page_in_front_only_shows_a_notice_that_reloads_on_a_click():
    js = SCRIPT.read_text(encoding="utf-8")

    for needle in (
        'var NOTICE_ID = "changelog-reload-button";',  # the element changelog_modal.py renders hidden
        "WT_VISIBLE_POLL_MS || 120000",  # asks every two minutes while in front: the same request, no other endpoint
        'document.visibilityState !== "visible") return;',  # and stays out of the hidden rounds
        'button.style.display = stored(NOTICE_KEY) === pair ? "none" : "";',  # unless this pair of builds was already reloaded from
        'sessionStorage.setItem(NOTICE_KEY, pageBuild() + ">" + serverBuild);',  # stored first, then the reload it was asked for
        "if (reloading) return;",  # once
    ):
        assert needle in js, needle
    assert js.count("window.location.reload()") == 2  # the idle one and the notice's: there is no third way to reload a page


def _nodes(tree):
    """Every component of a layout as ``/_dash-layout`` serves it, the root first; text children are left out."""
    yield tree
    children = ((tree.get("props") or {}).get("children") if isinstance(tree, dict) else None) or []
    for child in children if isinstance(children, list) else [children]:
        if isinstance(child, dict):
            yield from _nodes(child)


def test_the_page_carries_the_notice_hidden_next_to_the_novedades_button():
    """The layout the browser is given: ``app.py`` splats the elements of ``changelog_modal.py`` into the header actions, in order."""
    layout = dashboard_app.server.test_client().get("/_dash-layout").get_json()

    headers = [node for node in _nodes(layout) if "dashboard-hero-actions" in ((node.get("props") or {}).get("className") or "").split()]
    assert len(headers) == 1
    children = headers[0]["props"]["children"]
    ids = [(child.get("props") or {}).get("id") for child in children]
    at = ids.index("changelog-open-button")
    assert ids[at + 1] == "changelog-reload-button" and "changelog-modal" in ids[at + 2 :]
    notice = children[at + 1]
    assert notice["type"] == "Button" and notice["props"]["style"] == {"display": "none"}
