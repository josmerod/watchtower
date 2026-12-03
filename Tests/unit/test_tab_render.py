"""Render smoke tests for every dashboard tab (spec 15 T4).

Each test renders a tab's layout and asserts it returns a component without
raising, plus a couple of expected ids/strings. This catches wiring regressions
(dead ids, NameErrors, broken builders) that unit tests on helpers miss.

The tabs render in a subprocess whose project root is an empty temporary folder
(T-288). A tab builds its paths from the dashboard's ``get_project_root()`` when
it is imported, and dozens of test modules import the tabs before this one, so a
patch made here would come too late for them: in the session, the renders read
``data/`` of the checkout — the developer's real one — and a fragment bound to
data passed where the data was and skipped where it was not, as in CI. Every
environment renders the empty state now; the cases whose fragments are bound to
data skip everywhere, as they already did in CI, and what every environment
asserts is that a tab renders without raising, its shell ids included.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
MARK = "@@tab-render@@"
TIMEOUT_SECONDS = 300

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


# The empty states of the tabs still in English there; the games tab says «Faltan todos los archivos» since wave 7 (next tuple).
EMPTY_STATE_MARKERS = ("No 4chan Data", "No videos", "wt-icon-video-off", "Could not load", "failed to load", "No data")
# The same empty states in the tabs translated to Spanish (wave 7): 4chan says «Sin datos de 4chan».
EMPTY_STATE_MARKERS_ES = ("No se pudo cargar", "No se pudieron cargar", "Faltan todos los archivos", "Sin datos de 4chan")


# The code of the subprocess. Its arguments: the temporary root, the checkout, then the rows of RENDERERS as JSON.
# Both project roots are pointed at the temporary root before any tab is imported, so the renders can neither read
# nor write the checkout's data/, which in a developer's clone is the real one.
CHILD = r'''
import importlib
import json
import sys
from pathlib import Path

import dash_bootstrap_components as dbc
from dash import dcc

root, checkout, rows = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), json.loads(sys.argv[3])
SEARCH_BOX_IDS = json.loads(sys.argv[4])
assert Path.cwd().resolve().is_relative_to(root), Path.cwd()
sys.path.insert(0, str(checkout))

# The search boxes that must be the <input> itself (T-289); the parent passes its own tuple
SEARCH_BOXES = set(SEARCH_BOX_IDS)

import src.utils.file_system as file_system

file_system._global_fs_manager = file_system.FileSystemManager(project_root=root)
file_system.get_project_root = lambda: str(root)

import src.web.dashboard.utils as dashboard_utils

dashboard_utils.get_project_root = lambda: str(root)


def walk(node):
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    for child in children if isinstance(children, (list, tuple)) else [children]:
        yield from walk(child)


for module_name, function_name, fragments, empty_markers in rows:
    report = {"module": module_name, "raised": None, "layout_is_none": False, "empty_state": False, "missing": list(fragments), "unnamed_bars": 0, "null_ids": []}
    try:
        renderer = getattr(importlib.import_module(f"src.web.dashboard.components.{module_name}"), function_name)
        layout = renderer()
        if layout is None:
            report["layout_is_none"] = True
        else:
            rendered = str(layout)
            report["empty_state"] = any(marker in rendered for marker in empty_markers)
            report["missing"] = [fragment for fragment in fragments if fragment not in rendered]
            named = [node for node in walk(layout) if getattr(node, "id", None) is not None]
            report["unnamed_bars"] = sum(1 for node in named if isinstance(node, dbc.Tabs) and not node.id)
            report["null_ids"] = [str(node.id) for node in named if str(node.id).endswith("-tab-null")]
            report["search_boxes"] = {str(node.id): ("dbc" if isinstance(node, dbc.Input) else "dcc") for node in named if str(node.id) in SEARCH_BOXES and isinstance(node, (dbc.Input, dcc.Input))}
    except Exception as exc:
        report["raised"] = f"{type(exc).__name__}: {exc}"
    print("@@tab-render@@" + json.dumps(report, ensure_ascii=False), flush=True)
'''

# The search boxes of the tabs, which must be the <input> itself (T-289): with dcc.Input the class lands on a wrapper and
# the box inside it stays 211 px wide, whatever the column, and a long placeholder is cut. The Videos box is not here:
# its empty state draws no filters, so it is checked with data in Tests/web/dashboard/test_videos_opening.py.
SEARCH_BOXES = ("feeds-global-search-input", "news-global-search-input", "kg-global-search-input", "search-shortcuts-input")


def _render_all(root: Path) -> list[dict]:
    """Render every row of RENDERERS in a subprocess: one report per row."""
    (root / "cwd").mkdir(parents=True)
    environment = {key: value for key, value in os.environ.items() if not key.startswith("WATCHTOWER_")}
    environment["WATCHTOWER_PROJECT_ROOT"] = str(root)
    rows = [[module_name, function_name, fragments, list(EMPTY_STATE_MARKERS + EMPTY_STATE_MARKERS_ES)] for module_name, function_name, fragments in RENDERERS]
    process = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", CHILD, str(root), str(CHECKOUT), json.dumps(rows, ensure_ascii=False), json.dumps(SEARCH_BOXES)],
        cwd=root / "cwd",
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT_SECONDS,
    )
    reports = [json.loads(line[len(MARK) :]) for line in process.stdout.splitlines() if line.startswith(MARK)]
    rendered = [report["module"] for report in reports]
    assert rendered == [module_name for module_name, _, _ in RENDERERS], (
        f"the subprocess rendered {rendered} and ended with {process.returncode}\nstdout:\n{process.stdout[-3000:]}\nstderr:\n{process.stderr[-3000:]}"
    )
    return reports


@pytest.fixture(scope="module")
def rendered(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict]:
    """Every tab rendered once, over an empty temporary root."""
    return {report["module"]: report for report in _render_all(tmp_path_factory.mktemp("tab-render"))}


@pytest.mark.parametrize("module_name,function_name,expected_fragments", RENDERERS, ids=[m for m, _, _ in RENDERERS])
def test_tab_renders(module_name, function_name, expected_fragments, rendered):
    """Every tab renders without exploding and contains its key ids.

    Fragment assertions are skipped for legitimate empty states (no data for that component in the isolated root) —
    rendering the empty state is itself the pass.
    """
    report = rendered[module_name]
    assert report["raised"] is None, f"{module_name}.{function_name} raised {report['raised']}"
    assert not report["layout_is_none"], f"{module_name}.{function_name} returned None"
    if report["empty_state"] and report["missing"]:
        pytest.skip("no data for this component in the isolated root — empty state rendered")
    assert not report["missing"], f"{module_name}.{function_name} missing {report['missing']}"


def test_every_registered_tab_has_a_render_row():
    """A tab wired in ``app.py`` without a row here would ship without this guard."""
    from src.web.dashboard import app as dashboard_app

    wired = {renderer.__name__ for renderer in dashboard_app._TAB_RENDERERS.values()}
    covered = {function_name for _, function_name, _ in RENDERERS}

    assert sorted(wired - covered) == [], "add these tabs to RENDERERS"


def test_every_tab_bar_is_named_and_no_id_ends_in_tab_null(rendered):
    """Every ``dbc.Tabs`` of every tab carries an id, and no id of a layout ends in ``-tab-null`` (T-209).

    What a layout holds is as far as this test sees. The ``react-aria…-tab-null`` ids are made in the browser, by
    dbc 2.0.4 itself: the id of a bar lands on its ``ul`` and nothing the layout sets reaches its links, which all
    get that one id and an ``aria-controls`` that points to ``…-tabpane-null``. So this pins what the layout does
    control (every bar is named) and would catch an id of that shape written by hand; the DOM is asserted where a
    browser renders it, in ``Tests/e2e/test_dashboard_shell_e2e.py``, after ``assets/js/tab_ids.js`` has run.
    """
    for module_name, report in rendered.items():
        assert report["unnamed_bars"] == 0, f"{module_name}: {report['unnamed_bars']} dbc.Tabs without id"
        assert not report["null_ids"], f"{module_name}: {report['null_ids']}"


def test_every_search_box_is_the_input_itself(rendered):
    """T-289: a search box is a ``dbc.Input``.

    ``dcc.Input`` puts its class on a wrapper and leaves a 211 px box inside it, so the placeholder was cut whatever the
    width of the column. The four boxes are looked for in the layouts rendered over the empty root, where they all exist;
    the fifth, Videos, draws its filters only with data (``test_videos_opening.py``).
    """
    found: dict[str, str] = {box: kind for report in rendered.values() for box, kind in report.get("search_boxes", {}).items()}
    assert sorted(found) == sorted(SEARCH_BOXES), f"search boxes missing from a layout: {sorted(set(SEARCH_BOXES) - set(found))}"
    still_dcc = sorted(box for box, kind in found.items() if kind != "dbc")
    assert not still_dcc, f"still a dcc.Input: {still_dcc}"


def test_the_script_that_names_the_tab_links_is_served_and_watches_every_render():
    """T-209: the ``…-tab-null`` ids are made in the browser, so what mends them is a script among the assets."""
    import re
    from pathlib import Path

    from src.web.dashboard import app as dashboard_app

    script = Path(dashboard_app.__file__).parent / "assets" / "js" / "tab_ids.js"
    js = script.read_text(encoding="utf-8")

    assert script.is_file() and not re.search(dashboard_app.app.config.assets_ignore, "js/tab_ids.js")  # Dash serves it
    assert 'document.getElementById("react-entry-point")' in js  # the main bar is outside #tab-content
    assert "new MutationObserver(apply).observe(target, { childList: true, subtree: true, attributes: true, attributeFilter: [\"class\"] })" in js
    assert "if (named && link.id !== named) link.id = named;" in js
    assert 'link.setAttribute("aria-controls", panel.id)' in js


def test_the_script_says_when_a_bar_hides_links_beyond_its_edges():
    """T-316: on a phone the bars are one scrollable row without a scrollbar, and the fifth source of Benchmarks was nowhere for the eye. The pass marks the edges that hide links, once per frame and on the scroll of the reader; the stylesheet fades the marked edge, on a phone only."""
    from pathlib import Path

    from src.web.dashboard import app as dashboard_app

    js = (Path(dashboard_app.__file__).parent / "assets" / "js" / "tab_ids.js").read_text(encoding="utf-8")
    css = (Path(dashboard_app.__file__).parent / "assets" / "zz_visual_refresh.css").read_text(encoding="utf-8")

    assert "var scrolls = bar.scrollWidth > bar.clientWidth + 1;" in js  # a bar that fits, or one not on screen, has no edge
    assert 'bar.classList.toggle("wt-more-right", scrolls && bar.scrollLeft + bar.clientWidth < bar.scrollWidth - 1);' in js
    assert 'bar.classList.toggle("wt-more-left", scrolls && bar.scrollLeft > 1);' in js
    assert "window.requestAnimationFrame(markEveryBar)" in js  # one layout a frame serves every mutation of a render
    assert 'bar.addEventListener("scroll", function () { markMore(bar); }, { passive: true });' in js  # the fade follows the reader
    assert "window.addEventListener(\"resize\", scheduleMarking);" in js
    assert "scrollIntoView" not in js  # still the bar alone: the page does not jump
    for selector in ('.nav-tabs[role="tablist"].wt-more-right,', ".nav-tabs[role=\"tablist\"].wt-more-left,", "#dashboard-tabs.wt-more-right {", "#dashboard-tabs.wt-more-left {", ".nav-tabs[role=\"tablist\"].wt-more-left.wt-more-right,"):
        assert selector in css, selector
    assert css.index("@media (max-width: 768.2px)") < css.index(".wt-more-right") < css.index("/* The legacy mobile sheet")  # inside the block of the phone


def test_the_script_brings_the_active_link_of_a_bar_that_scrolls_into_view():
    """T-169: the bar of the Garden opens on «Open Source», the ninth link, out of sight on a phone. The pass scrolls the bar, never the page, and only when the active link changes: a bar the reader is scrolling by hand is left alone."""
    from pathlib import Path

    from src.web.dashboard import app as dashboard_app

    js = (Path(dashboard_app.__file__).parent / "assets" / "js" / "tab_ids.js").read_text(encoding="utf-8")

    assert 'bar.querySelector(\'.nav-link.active[role="tab"]\')' in js  # dbc 2.0 marks the link with the class alone, no aria-selected
    assert "if (bar.dataset.wtActiveLink === active.id) return;" in js  # once per change, not after every render
    assert "scroller.scrollLeft" in js and "scrollIntoView" not in js  # the bar alone: the page does not jump
    assert js.index("forEach(nameLinks)") < js.index("forEach(revealActive)")  # the ids are copied first: a change is told by them
