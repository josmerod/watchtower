"""E2E: the Ctrl+K palette searches where the page says the API lives, and shows only hits (T-121).

The dashboard is the real one; whatever tag ``app.py`` renders, each test decides what the head holds — the tag of the test, or none —
from the page, before the palette reads it. The search API is answered by the test for every candidate, so nothing here reaches the
network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.e2e

INPUT = "#wt-palette-input"
LIST = "#wt-palette-list"
DECLARED = "https://api.example.test"
HEAD = """
document.addEventListener('DOMContentLoaded', () => {  // the palette reads the tag when a search is asked for, not before
  document.querySelectorAll('meta[name="wt-api-base"]').forEach(meta => meta.remove());  // whatever the page was served with
  %s
});
"""
WRITE_TAG = "const meta = document.createElement('meta'); meta.name = 'wt-api-base'; meta.content = '%s'; document.head.appendChild(meta);" % DECLARED
HIT = {"title": "Python OOP", "url": "https://example.test/oop", "kind": "video", "source": "Data with Baraa"}


def _seen_version() -> str:
    """The version of ``changelog.json``: seen, so that the Novedades modal stays out of the way (as in conftest.py)."""
    return str(json.loads((Path(__file__).resolve().parents[2] / "changelog.json").read_text(encoding="utf-8"))["version"])


def _opened(page, dashboard_url, wait_for_shell, *, tagged: bool) -> None:
    """The dashboard, its head holding the tag of the test — or no tag at all."""
    page.add_init_script(HEAD % (WRITE_TAG if tagged else ""))
    page.add_init_script("try { localStorage.setItem('wt_changelog_version', %s); } catch (e) {}" % json.dumps(_seen_version()))
    page.goto(dashboard_url, wait_until="domcontentloaded")
    wait_for_shell(page)
    tags = page.evaluate("() => Array.from(document.querySelectorAll('meta[name=\"wt-api-base\"]'), meta => meta.content)")
    assert tags == ([DECLARED] if tagged else []), tags


def _search(page, term: str) -> None:
    page.keyboard.press("Control+k")
    page.wait_for_function("() => document.activeElement && document.activeElement.id === 'wt-palette-input'", timeout=10_000)
    page.keyboard.type(term)


def _rows(page) -> list[str]:
    """What the list says, one entry per line: the group headers and the rows under them."""
    return page.locator(LIST).evaluate("el => Array.from(el.children).map(child => child.textContent.trim())")


def _answers(page, body: str, content_type: str) -> list[str]:
    """Answer every ``/api/v1/search`` the page asks for with ``body``, and keep the URLs it asked."""
    asked = []

    def answer(route):
        asked.append(route.request.url)
        route.fulfill(status=200, content_type=content_type, body=body)

    page.route("**/api/v1/search**", answer)
    return asked


def _wait_until(page, condition) -> None:
    for _ in range(100):
        if condition():
            return
        page.wait_for_timeout(100)
    raise AssertionError("the page never got there")


def test_the_palette_asks_the_declared_base_first_and_lists_the_hits(page, dashboard_url, wait_for_shell):
    asked = _answers(page, json.dumps({"query": "python", "count": 1, "items": [HIT]}), "application/json")
    _opened(page, dashboard_url, wait_for_shell, tagged=True)

    _search(page, "python")
    page.wait_for_function("() => document.getElementById('wt-palette-list').textContent.includes('Python OOP')", timeout=10_000)

    assert asked[0] == DECLARED + "/api/v1/search?q=python&limit=10"
    assert all(url.startswith(DECLARED) for url in asked), asked  # it worked: the candidates of the page's address are not tried
    assert _rows(page)[-2:] == ["Resultados", "Python OOP" + "video · Data with Baraa"], _rows(page)  # the shortcuts that match come first, as before


def test_an_answer_that_is_not_json_is_sin_resultados_never_a_row(page, dashboard_url, wait_for_shell):
    asked = _answers(page, "<html><body><h1>Watchtower Dashboard</h1><div id='react-entry'>the layout</div></body></html>", "text/html")
    _opened(page, dashboard_url, wait_for_shell, tagged=True)

    _search(page, "zzqxv")  # no shortcut matches: the list is the search's alone
    page.wait_for_function("() => document.getElementById('wt-palette-list').textContent.includes('Sin resultados.')", timeout=10_000)

    shown = _rows(page)
    assert "Watchtower Dashboard" not in " ".join(shown) and "react-entry" not in " ".join(shown)  # the HTML never became a row
    assert shown == ["Resultados", "Sin resultados."], shown
    assert asked[0].startswith(DECLARED) and len(asked) >= 2  # the declared base, then the candidates of before, all refused the same way


@pytest.mark.parametrize(
    ("body", "forbidden"),
    [
        ('{"items": "<b>row</b>"}', "<b>"),
        ('{"items": [{"title": "javascript", "url": "javascript:alert(1)"}]}', "javascript:alert"),
        ('{"items": [{"title": "relative", "url": "/inside/the/page"}]}', "relative"),
        ('{"items": [{"url": "https://example.test/no-title"}]}', "no-title"),
        ('{"items": {"title": "an object, not a list"}}', "an object"),
        ("[]", "[]"),
        ("not json at all", "not json"),
    ],
    ids=["string", "javascript-url", "relative-url", "no-title", "object", "empty-list", "not-json"],
)
def test_only_a_well_formed_hit_makes_a_row(page, dashboard_url, wait_for_shell, body, forbidden):
    _answers(page, body, "application/json")
    _opened(page, dashboard_url, wait_for_shell, tagged=True)

    _search(page, "zzqxv")
    page.wait_for_function("() => document.getElementById('wt-palette-list').textContent.includes('Sin resultados.')", timeout=10_000)

    shown = _rows(page)
    assert forbidden not in " ".join(shown), shown
    assert shown == ["Resultados", "Sin resultados."], shown


def test_without_the_tag_the_candidates_are_those_of_before(page, dashboard_url, wait_for_shell):
    asked = _answers(page, json.dumps({"query": "python", "count": 0, "items": []}), "application/json")
    _opened(page, dashboard_url, wait_for_shell, tagged=False)

    _search(page, "python")
    _wait_until(page, lambda: _rows(page)[-1] == "Sin resultados.")

    assert asked[0] == dashboard_url + "/api/v1/search?q=python&limit=10"  # the origin of the page, as before T-121


def test_the_palette_keeps_its_focus_after_the_novedades_modal_closes(page, dashboard_url, wait_for_shell):
    """T-342: the modal gives the focus back to whatever had it before it opened once its fade-out ends, some 300 ms after it
    closes. A palette opened in that window lost its input the moment it opened, and every key fell dead."""
    page.goto(dashboard_url, wait_until="domcontentloaded")
    wait_for_shell(page)
    page.wait_for_selector(".modal.show", timeout=10_000)  # a browser that has not seen this version: the modal opens by itself
    page.wait_for_timeout(600)  # its fade-in is over

    page.click("#changelog-modal-close")
    page.keyboard.press("Control+k")  # at once: inside the window of the fade-out
    page.wait_for_timeout(900)  # by now the modal has given the focus back
    page.keyboard.type("python")

    assert page.locator(".modal.show").count() == 0
    assert page.evaluate("() => document.activeElement && document.activeElement.id") == "wt-palette-input"
    assert page.locator(INPUT).input_value() == "python"
