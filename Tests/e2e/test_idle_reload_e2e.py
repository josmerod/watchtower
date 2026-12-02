"""E2E: a page drawn from another build reloads itself only once it is not in front and idle (T-191).

The dashboard is the real one; ``/layout-build`` is answered by the test with another build, so the page is stale
from the first check on. ``document.visibilityState`` is faked from the page: Chromium keeps every page it drives
visible, and whether a tab is in front is the browser's business, not the page's.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.e2e

HOOKS = """
window.WT_RELOAD_POLL_MS = 300;
window.WT_IDLE_MS = 400;
window.__wtHidden = false;
Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (window.__wtHidden ? 'hidden' : 'visible') });
"""


@pytest.fixture()
def stale_page(page, dashboard_url):
    """The dashboard in front, its build stale on the server, with a marker that only survives without a reload."""
    page.route("**/layout-build", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"build": "another-build"})))
    page.add_init_script("try { localStorage.setItem('wt_changelog_version', %s); } catch (e) {}" % json.dumps(_seen_version()))
    page.add_init_script(HOOKS)
    page.goto(dashboard_url, wait_until="domcontentloaded")
    page.wait_for_selector(".nav-link", timeout=30_000)
    page.wait_for_timeout(1500)  # the layout has mounted and its last request has landed
    page.evaluate("() => { window.__wtProbe = 1; }")
    return page


def _seen_version() -> str:
    """The version of ``changelog.json``: seen, so that the Novedades modal stays out of the way (as in conftest.py)."""
    return str(json.loads((Path(__file__).resolve().parents[2] / "changelog.json").read_text(encoding="utf-8"))["version"])


def _hide(page) -> None:
    page.evaluate("() => { window.__wtHidden = true; document.dispatchEvent(new Event('visibilitychange')); }")


def test_a_page_in_front_asks_nothing_in_the_idle_rounds_and_stays(stale_page):
    """The idle rounds come and go, and the page in front asks nothing through them and is not reloaded.

    The idle reload is for a page that is not in front (T-191): with ``WT_RELOAD_POLL_MS`` at 300 ms, five rounds
    pass in the wait. A page in front does ask for the build since T-238, every two minutes (``noticeTick``, 120 s
    here, so not within the wait), and then only shows the notice: ``test_new_version_notice_e2e.py`` covers that.
    """
    asked = []
    stale_page.on("request", lambda request: asked.append(request.url) if "/layout-build" in request.url else None)

    stale_page.wait_for_timeout(1500)

    assert asked == [] and stale_page.evaluate("() => window.__wtProbe") == 1


def test_a_page_that_is_not_in_front_reloads_once_it_is_idle(stale_page):
    _hide(stale_page)

    stale_page.wait_for_function("() => window.__wtProbe === undefined", timeout=10_000)  # the reload
    stale_page.wait_for_selector(".nav-link", timeout=30_000)

    assert stale_page.evaluate("() => Number(sessionStorage.getItem('wt_idle_reload_at')) > 0")  # and the guard was written


def test_a_page_that_is_not_in_front_but_busy_stays_until_it_is_idle(stale_page):
    stale_page.evaluate("() => { window.__wtKeepAwake = setInterval(() => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'a' })), 50); }")
    stale_page.wait_for_timeout(300)  # the first key has landed: the page was idle until it did
    _hide(stale_page)
    stale_page.wait_for_timeout(1500)

    assert stale_page.evaluate("() => window.__wtProbe") == 1  # keys are still coming
    stale_page.evaluate("() => clearInterval(window.__wtKeepAwake)")
    stale_page.wait_for_function("() => window.__wtProbe === undefined", timeout=10_000)
    stale_page.wait_for_selector(".nav-link", timeout=30_000)


def test_a_page_does_not_reload_twice_in_ten_minutes(stale_page):
    """Still stale after the reload (the test keeps answering another build): the guard holds the page."""
    _hide(stale_page)
    stale_page.wait_for_function("() => window.__wtProbe === undefined", timeout=10_000)
    stale_page.wait_for_selector(".nav-link", timeout=30_000)
    stale_page.evaluate("() => { window.__wtProbe = 2; }")

    _hide(stale_page)
    stale_page.wait_for_timeout(1500)

    assert stale_page.evaluate("() => window.__wtProbe") == 2
