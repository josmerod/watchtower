"""Render smoke tests for every dashboard tab (spec 15 T4).

Each test renders a tab's layout and asserts it returns a component without
raising, plus a couple of expected ids/strings. This catches wiring regressions
(dead ids, NameErrors, broken builders) that unit tests on helpers miss.
"""

import pytest

RENDERERS = [
    # "Salud de fuentes" dots removed from News (user feedback 2026-08-27 → T-062);
    # "🔎 Global" is now the LAST subtab (T-061)
    ("news_tab", "render_news_tab", ["news-global-search-input", "news-mark-all-read"]),
    # T-131: Hacker News, Indie Hackers, Medium, the Kagi feeds and Podcasts, built when a subtab is opened
    ("feeds_tab", "render_feeds_tab", ["feeds-source-tabs-main", "feeds-global-search-input", "feeds-mark-all-read"]),
    ("knowledge_garden_tab", "render_knowledge_garden_tab", ["kg-global-search-input", "Guardados", "knowledge-source-tabs-main"]),
    # Shortcuts tab hidden from nav (user feedback 2026-08-27 → T-060) but the
    # renderer must keep working for when it comes back
    ("shortcuts_tab", "render_shortcuts_tab", []),
    ("videos_tab", "render_videos_tab", ["videos-sort-by", "videos-container"]),
    ("courses_tab", "render_courses_tab", ["courses-global-search", "courses-main-tabs"]),
    ("fourchan_tab", "render_fourchan_tab", ["4chan-global-search"]),
    # T-148: Deals dissolved into it (Lifetimo), plus the keyless Product Hunt feed (T-132)
    ("scavenging_tab", "render_scavenging_tab", ["🛒 Shopping + Scavenging"]),  # the title is there with data and without
    ("valencia_events_new_tab", "render_valencia_events_tab", []),
    ("cinema_tab", "render_cinema_tab", ["cinema-results", "🎬 Cine"]),
    ("spanish_public_aid_tab", "render_spanish_public_aid_tab", []),
    ("arxiv_research_tab", "render_arxiv_research_tab", []),
    ("benchmarks_tab", "render_benchmarks_tab", []),
    ("tech_radar_tab", "render_tech_radar_tab", ["tech-radar-plot"]),
    # T-141: the rankings of skills.sh, Linkly, Smithery, mcp.so, the GitHub MCP registry and artifacta, built when a subtab is opened
    ("skills_mcp_tab", "render_skills_mcp_tab", ["skills-mcp-source-tabs", "Skills & MCPs"]),
    ("markets_tab", "render_markets_tab", ["markets-portfolio-toggle", "markets-portfolio-table"]),
    ("security_tab", "render_security_tab", []),
    ("games_tab", "render_games_tab", ["games-sub-tabs"]),
    ("price_watch_tab", "render_price_watch_tab", ["price-watch-search", "price-watch-results"]),
    ("notifications_tab", "render_notifications_tab", []),
    ("metrics_tab", "render_metrics_tab", ["metrics-table-container", "metrics-update-interval"]),
    ("digest_tab", "render_digest_tab", ["digest-content"]),
]


def _render(module_name: str, function_name: str):
    import importlib

    module = importlib.import_module(f"src.web.dashboard.components.{module_name}")
    renderer = getattr(module, function_name)
    return renderer()


# The empty states of the tabs still in English there; the games tab says «Faltan todos los archivos» since wave 7 (next tuple).
EMPTY_STATE_MARKERS = ("No 4chan Data", "No videos", "wt-icon-video-off", "Could not load", "failed to load", "No data")
# The same empty states in the tabs translated to Spanish (wave 7): 4chan says «Sin datos de 4chan».
EMPTY_STATE_MARKERS_ES = ("No se pudo cargar", "No se pudieron cargar", "Faltan todos los archivos", "Sin datos de 4chan")


@pytest.mark.parametrize("module_name,function_name,expected_fragments", RENDERERS, ids=[m for m, _, _ in RENDERERS])
def test_tab_renders(module_name, function_name, expected_fragments):
    """Every tab renders without exploding and contains its key ids.

    Fragment assertions are skipped for legitimate empty states (no local
    data for that component) — rendering the empty state is itself the pass.
    """
    layout = _render(module_name, function_name)
    assert layout is not None
    rendered = str(layout)
    if any(marker in rendered for marker in EMPTY_STATE_MARKERS + EMPTY_STATE_MARKERS_ES) and not any(f in rendered for f in expected_fragments):
        pytest.skip("no local data for this component — empty state rendered")
    for fragment in expected_fragments:
        assert fragment in rendered, f"{module_name}.{function_name} missing '{fragment}'"


def test_every_registered_tab_has_a_render_row():
    """A tab wired in ``app.py`` without a row here would ship without this guard."""
    from src.web.dashboard import app as dashboard_app

    wired = {renderer.__name__ for renderer in dashboard_app._TAB_RENDERERS.values()}
    covered = {function_name for _, function_name, _ in RENDERERS}

    assert sorted(wired - covered) == [], "add these tabs to RENDERERS"


def _walk(node):
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    for child in children if isinstance(children, (list, tuple)) else [children]:
        yield from _walk(child)


def test_every_tab_bar_is_named_and_no_id_ends_in_tab_null():
    """Every ``dbc.Tabs`` of every tab carries an id, and no id of a layout ends in ``-tab-null`` (T-209).

    What a layout holds is as far as this test sees. The ``react-aria…-tab-null`` ids are made in the browser, by
    dbc 2.0.4 itself: the id of a bar lands on its ``ul`` and nothing the layout sets reaches its links, which all
    get that one id and an ``aria-controls`` that points to ``…-tabpane-null``. So this pins what the layout does
    control (every bar is named) and would catch an id of that shape written by hand; the DOM is asserted where a
    browser renders it, in ``Tests/e2e/test_dashboard_shell_e2e.py``, after ``assets/js/tab_ids.js`` has run.
    """
    import dash_bootstrap_components as dbc

    for module_name, function_name, _ in RENDERERS:
        named = [node for node in _walk(_render(module_name, function_name)) if getattr(node, "id", None) is not None]
        assert all(bar.id for bar in named if isinstance(bar, dbc.Tabs)), f"{module_name}: a dbc.Tabs without id"
        assert not [node.id for node in named if str(node.id).endswith("-tab-null")], module_name


def test_the_script_that_names_the_tab_links_is_served_and_watches_every_render():
    """T-209: the ``…-tab-null`` ids are made in the browser, so what mends them is a script among the assets."""
    import re
    from pathlib import Path

    from src.web.dashboard import app as dashboard_app

    script = Path(dashboard_app.__file__).parent / "assets" / "js" / "tab_ids.js"
    js = script.read_text(encoding="utf-8")

    assert script.is_file() and not re.search(dashboard_app.app.config.assets_ignore, "js/tab_ids.js")  # Dash serves it
    assert 'document.getElementById("react-entry-point")' in js  # the main bar is outside #tab-content
    assert "new MutationObserver(apply).observe(target, { childList: true, subtree: true })" in js
    assert "if (named && link.id !== named) link.id = named;" in js
    assert 'link.setAttribute("aria-controls", panel.id)' in js


def test_the_script_brings_the_active_link_of_a_bar_that_scrolls_into_view():
    """T-169: the bar of the Garden opens on «Open Source», the ninth link, out of sight on a phone. The pass scrolls the bar, never the page, and only when the active link changes: a bar the reader is scrolling by hand is left alone."""
    from pathlib import Path

    from src.web.dashboard import app as dashboard_app

    js = (Path(dashboard_app.__file__).parent / "assets" / "js" / "tab_ids.js").read_text(encoding="utf-8")

    assert 'bar.querySelector(\'.nav-link.active[role="tab"]\')' in js  # dbc 2.0 marks the link with the class alone, no aria-selected
    assert "if (bar.dataset.wtActiveLink === active.id) return;" in js  # once per change, not after every render
    assert "scroller.scrollLeft" in js and "scrollIntoView" not in js  # the bar alone: the page does not jump
    assert js.index("forEach(nameLinks)") < js.index("forEach(revealActive)")  # the ids are copied first: a change is told by them
