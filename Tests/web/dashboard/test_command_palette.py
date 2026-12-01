"""The Ctrl+K palette asks the search API where the page says it lives, and shows only hits (T-121).

On the public dashboard the API lives on another hostname and the page's own ``/api/v1/search`` answers the dashboard's HTML with a
200. ``command_palette.js`` reads ``<meta name="wt-api-base">`` — carried by ``app.py``, which adds it — and tries that base first; without
the tag it keeps the candidates it tried before (the origin of the page, then the same host on the API's port). Whatever comes back is a
hit or nothing: an answer that is not the search endpoint's JSON is «Sin resultados.», never a row. These tests pin the words of the
script; ``Tests/e2e/test_command_palette_search_e2e.py`` runs it in a browser with the API answered by the test.
"""

from __future__ import annotations

import re
from pathlib import Path

from src.web.dashboard import app as dashboard_app

SCRIPT = Path(dashboard_app.__file__).parent / "assets" / "js" / "command_palette.js"


def test_the_script_is_served_and_asks_the_base_of_the_page_first():
    js = SCRIPT.read_text(encoding="utf-8")

    assert SCRIPT.is_file() and not re.search(dashboard_app.app.config.assets_ignore, "js/command_palette.js")  # Dash serves it
    for needle in (
        'var API_META = "wt-api-base";',  # the tag app.py renders in the head
        "document.querySelector('meta[name=\"' + API_META + '\"]')",  # read when a search is asked for
        "[declared].concat(",  # that base goes first...
        "rest.filter(function (c) { return c !== declared; })",  # ...and is not tried twice
        "loc.origin",  # the candidates of before stay behind it
        '"/api/v1/search?q="',
        '"&limit=" + REMOTE_LIMIT',
    ):
        assert needle in js, needle


def test_only_the_shape_of_the_search_endpoint_makes_a_row():
    js = SCRIPT.read_text(encoding="utf-8")

    for needle in (
        "Array.isArray(body.items)",  # not a string, not an object: the dashboard's HTML never gets here as rows
        "/^https?:\\/\\//i.test(item.url)",  # a link the page may open: never another scheme
        'typeof item.title === "string"',  # a row says something
        '"Sin resultados."',  # anything else, and an answer that is not JSON, is shown as this
        '"Cargando…"',  # the glossary's «mientras carga», while the search is on its way
    ):
        assert needle in js, needle


def test_the_page_tells_the_palette_where_the_api_lives():
    """T-121: the palette reads the tag first. On the public dashboard the page's own ``/api/*`` is the dashboard's HTML, and the API
    lives on another hostname; without the tag the palette tries the page's address and shows nothing."""
    page = dashboard_app.server.test_client().get("/").get_data(as_text=True)
    assert '<meta name="wt-api-base" content="https://watchtower-api.josmerod.es">' in page
