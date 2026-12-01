"""A hidden, idle page reloads itself after a deploy (T-191).

A page keeps the layout and the callbacks it was loaded with. After a deploy, a tab left open asks for callbacks
that no longer exist and answers nothing until someone reloads it (T-175 made the server answer 204 and say so).
The page now carries the build it was drawn from, the server serves the one it runs on, and ``changelog_state.js``
reloads a page that is not in front, has been idle for a minute and sees the two differ. What the browser does with
it is pinned by ``Tests/e2e/test_idle_reload_e2e.py``; these tests keep the two ends of it honest.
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
        'document.visibilityState !== "hidden") return;',  # a page in front asks nothing
        "inFlight === 0",  # no Dash request on its way
        '!document.querySelector("._dash-loading")',  # no component loading
        'var LAST_KEY = "wt_idle_reload_at";',  # and at most once in ten minutes
        "sessionStorage.getItem(LAST_KEY)",
        "window.location.reload()",
    ):
        assert needle in js, needle
