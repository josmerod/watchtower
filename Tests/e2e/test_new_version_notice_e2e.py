"""E2E: a page in front of another build shows the notice, and reloads only when the notice is clicked (T-238).

The dashboard is the real one; ``/layout-build`` is answered by the test with another build, so the page is stale
from the first round on. ``document.visibilityState`` is faked from the page, as in ``test_idle_reload_e2e.py``:
whether a tab is in front is the browser's business, not the page's.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.e2e

HOOKS = """
window.WT_VISIBLE_POLL_MS = 300;
window.__wtHidden = false;
Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (window.__wtHidden ? 'hidden' : 'visible') });
"""

NOTICE = "#changelog-reload-button"
OTHER_BUILD = "another-build"


@pytest.fixture()
def front_page(page, dashboard_url, wait_for_shell):
    """The dashboard in front, asking for the server's build every 300 ms, with a marker that only survives without a reload."""
    page.add_init_script("try { localStorage.setItem('wt_changelog_version', %s); } catch (e) {}" % json.dumps(_seen_version()))
    page.add_init_script(HOOKS)
    page.goto(dashboard_url, wait_until="domcontentloaded")
    wait_for_shell(page)
    page.wait_for_timeout(1500)  # the layout has mounted and its last request has landed
    page.evaluate("() => { window.__wtProbe = 1; }")
    return page


@pytest.fixture()
def stale_page(front_page):
    """The same page, the server now of another build."""
    front_page.route("**/layout-build", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"build": OTHER_BUILD})))
    return front_page


def _seen_version() -> str:
    """The version of ``changelog.json``: seen, so that the Novedades modal stays out of the way (as in conftest.py)."""
    return str(json.loads((Path(__file__).resolve().parents[2] / "changelog.json").read_text(encoding="utf-8"))["version"])


def _reload_happened(page, wait_for_shell) -> None:
    page.wait_for_function("() => window.__wtProbe === undefined", timeout=10_000)
    wait_for_shell(page)


def test_a_page_in_front_of_another_build_shows_the_notice_and_stays(stale_page):
    stale_page.wait_for_selector(NOTICE, state="visible", timeout=10_000)

    assert stale_page.locator(NOTICE).text_content() == "Hay una versión nueva · Recargar"
    header = stale_page.evaluate("() => [document.getElementById('changelog-reload-button').parentElement.className, document.getElementById('changelog-reload-button').previousElementSibling.id]")
    assert "dashboard-hero-actions" in header[0].split() and header[1] == "changelog-open-button"  # in the header, right after Novedades
    stale_page.wait_for_timeout(1500)  # five more rounds of another build

    assert stale_page.evaluate("() => window.__wtProbe") == 1  # a page in front is never reloaded on its own
    assert stale_page.evaluate("() => sessionStorage.getItem('wt_idle_reload_at')") is None


def test_clicking_the_notice_reloads_once_and_it_does_not_come_back_for_the_same_builds(stale_page, wait_for_shell):
    """The server still answers another build after the reload (the test keeps it so): the notice stays away."""
    stale_page.wait_for_selector(NOTICE, state="visible", timeout=10_000)
    pair = stale_page.evaluate("() => document.querySelector('meta[name=\"wt-layout-build\"]').content + '>" + OTHER_BUILD + "'")

    stale_page.locator(NOTICE).click()
    _reload_happened(stale_page, wait_for_shell)
    stale_page.evaluate("() => { window.__wtProbe = 2; }")
    stale_page.wait_for_timeout(1500)

    assert stale_page.evaluate("() => sessionStorage.getItem('wt_new_version_reloaded')") == pair
    assert stale_page.locator(NOTICE).is_visible() is False
    assert stale_page.evaluate("() => window.__wtProbe") == 2


def test_the_notice_goes_away_when_the_server_runs_the_build_of_the_page_again(stale_page):
    stale_page.wait_for_selector(NOTICE, state="visible", timeout=10_000)

    stale_page.unroute("**/layout-build")  # the real server answers: a rollback, or the swap being undone

    stale_page.wait_for_function("() => document.getElementById('changelog-reload-button').style.display === 'none'", timeout=10_000)
    assert stale_page.evaluate("() => window.__wtProbe") == 1


def test_a_page_of_the_build_the_server_runs_shows_no_notice_and_asks_every_few_minutes(front_page):
    asked = []
    front_page.on("request", lambda request: asked.append(request.url) if "/layout-build" in request.url else None)
    front_page.wait_for_timeout(1200)

    assert len(asked) >= 2  # the page in front asks at its own cadence
    assert front_page.locator(NOTICE).is_visible() is False
    assert front_page.evaluate("() => window.__wtProbe") == 1
    assert front_page.evaluate("() => sessionStorage.getItem('wt_new_version_reloaded')") is None
