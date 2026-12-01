"""The dashboard in three browser engines: Chromium, Firefox and WebKit (T-266).

Every spec runs once per engine and skips itself when that engine's build is not installed: CI installs Chromium
only (``uv run playwright install firefox webkit`` adds the other two).

The dashboard is one this module starts itself: the temp-root launcher
(``.agents/skills/dashboard-tab/scripts/run_dashboard_temp_root.py``) over an empty ``tmp_path`` root that this
module seeds with synthetic Valencia events and a synthetic «Precios» snapshot. Nothing here reads the checkout's
``data/`` or the user's real product list (the conftest's ``dashboard_url`` serves the checkout: these specs do not
use it), no spec clicks a star, and no request leaves the machine: external requests are aborted, so the map view
shows its fallback instead of loading Leaflet from a CDN.

The viewport is a phone (390 px), the width at which the engines differ most.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psutil
import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, Playwright, Route

pytestmark = pytest.mark.e2e

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = PROJECT_ROOT / ".agents" / "skills" / "dashboard-tab" / "scripts" / "run_dashboard_temp_root.py"
ENGINES = ("chromium", "firefox", "webkit")
WIDTH, HEIGHT = 390, 844
SERVER_START_TIMEOUT_SECONDS = 120
MADRID = ZoneInfo("Europe/Madrid")
NOW = datetime.now(MADRID)
WEEKDAYS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
VALENCIA_TOWN_HALL = (39.4699, -0.3763)
CATEGORIES = ("música", "teatro", "deporte", "tech")
ZONES = ("Ciutat Vella", "Ruzafa", "Extramurs", "Quatre Carreres")
EVENTS = 12
PRECIOS_PER_PAGE = 8
PRECIOS_PRODUCTS = 12
DASH_CALLBACK = "_dash-update-component"


@dataclass
class EnginePage:
    """A page of one engine, open on the dashboard, and the exceptions the page threw."""

    engine: str
    page: Page
    errors: list[str] = field(default_factory=list)


# --- the data -------------------------------------------------------------------------------------


def _event(number: int, day: int, hour: str, category: str, zone: str, lat: float, lon: float) -> dict[str, object]:
    """An event as the ETL of T-143 stores it: aware ISO moments, the readable local form next to them, and the geocode of T-219."""
    start = datetime.combine(NOW.date() + timedelta(days=day), datetime.strptime(hour, "%H:%M").time(), tzinfo=MADRID)
    end = start + timedelta(hours=2)
    return {
        "title": f"Evento de prueba {number}",
        "url": f"https://example.invalid/eventos/{number}",
        "source": "fixture",
        "category": category,
        "description": f"Descripción del evento {number}",
        "start_date": start.date().isoformat(),
        "end_date": "",
        "venue": f"Lugar {number}",
        "address": f"Calle {number}",
        "price": 0,
        "price_info": "",
        "is_free": True,
        "tags": [],
        "start_at": start.isoformat(),
        "end_at": end.isoformat(),
        "all_day": False,
        "start_local": f"{WEEKDAYS[start.weekday()]} {start:%d/%m/%Y} · {start:%H:%M}",
        "zone": zone,
        "lat": lat,
        "lon": lon,
    }


def valencia_events(count: int = EVENTS) -> list[dict[str, object]]:
    """``count`` events over today and the two next days, each with its category, its zone and a point around the town hall."""
    lat, lon = VALENCIA_TOWN_HALL
    return [
        _event(
            number,
            day=number % 3,
            hour=f"{10 + number % 8:02d}:00",
            category=CATEGORIES[number % len(CATEGORIES)],
            zone=ZONES[number % len(ZONES)],
            lat=lat + (number - count / 2) * 0.004,
            lon=lon + (number - count / 2) * 0.006,
        )
        for number in range(count)
    ]


def _product(number: int) -> dict[str, object]:
    """One row of the snapshot as the ETL writes it (the shape of Tests/web/dashboard/test_price_watch_tab.py)."""
    return {
        "product_id": f"p-{number}",
        "name": f"Producto {number}",
        "condition": "new",
        "target_price": 10.0,
        "currency": "EUR",
        "platform": "shopmania",
        "platform_label": "ShopMania",
        "price": 10.0 + number,
        "previous_price": None,
        "lowest_ever": 10.0 + number,
        "date": NOW.date().isoformat(),
        "checked_at": NOW.isoformat(),
        "url": f"https://shopmania.test/p-{number}",
        "title": None,
        "under_target": False,
        "source_lowest": None,
        "detail": "",
    }


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _seed(data: Path) -> None:
    """The files the two specs read: the events of Valencia, and «Precios» (its list file has only to exist)."""
    _write_json(data / "valencia_events" / "valencia_events.json", valencia_events())
    _write_json(data / "price_watch" / "products.json", {"products": []})
    _write_json(data / "price_watch" / "price_watch_latest.json", {"generated_at": NOW.isoformat(), "products": PRECIOS_PRODUCTS, "rows": [_product(number) for number in range(PRECIOS_PRODUCTS)]})


# --- the dashboard --------------------------------------------------------------------------------


def _free_port() -> int:
    """A port the OS is not using right now."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stop_dashboard(pid: int, port: int) -> None:
    """Stop the dashboard by process id, once its command line says it is ours: the launcher, on our port."""
    try:
        process = psutil.Process(pid)
        command = " ".join(process.cmdline())
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return
    if LAUNCHER.name not in command or f"--port {port}" not in command:
        return  # not ours any more: never signal a process we cannot recognise
    process.terminate()
    try:
        process.wait(timeout=15)
    except psutil.TimeoutExpired:
        process.kill()
        process.wait(timeout=15)


def _changelog_version() -> str:
    """The deployed changelog version, so the pages look like returning visitors and the 🆕 modal never auto-opens."""
    try:
        return str(json.loads((PROJECT_ROOT / "changelog.json").read_text(encoding="utf-8"))["version"])
    except (OSError, ValueError, KeyError):
        return "e2e-no-changelog"


@pytest.fixture(scope="session")
def temp_dashboard_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Start the dashboard once over a temporary root seeded with the synthetic data; yield its URL."""
    root = tmp_path_factory.mktemp("browser-engines")
    _seed(root / "data")
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    process = subprocess.Popen(
        [sys.executable, str(LAUNCHER), "--port", str(port), "--root", str(root), "--no-copy"],
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.time() + SERVER_START_TIMEOUT_SECONDS
        while time.time() < deadline:
            if process.poll() is not None:
                pytest.fail(f"the dashboard exited early with code {process.returncode}")
            try:
                with urllib.request.urlopen(f"{url}/", timeout=2) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(1)
        else:
            pytest.fail(f"the dashboard did not answer within {SERVER_START_TIMEOUT_SECONDS}s")
        yield url
    finally:
        _stop_dashboard(process.pid, port)


# --- the engines ----------------------------------------------------------------------------------

_launchable: dict[str, bool] = {}


def _engine_launchable(playwright: Playwright, engine: str) -> bool:
    """Whether the engine's build can launch, tried once per session: a missing build skips, it never fails."""
    if engine not in _launchable:
        try:
            getattr(playwright, engine).launch(headless=True).close()
        except PlaywrightError as exc:
            _launchable[engine] = False
            print(f"playwright {engine} cannot launch: {str(exc).splitlines()[0][:160]}")
        else:
            _launchable[engine] = True
    return _launchable[engine]


def _local_only(base: str) -> Callable[[Route], None]:
    """Let the dashboard's own requests through, abort the rest: no CDN, no tiles, no real service."""

    def handle(route: Route) -> None:
        route.continue_() if route.request.url.startswith(base) else route.abort()

    return handle


@pytest.fixture(params=ENGINES)
def engine_page(request: pytest.FixtureRequest, playwright: Playwright, temp_dashboard_url: str) -> Iterator[EnginePage]:
    """A page of one engine, 390 px wide, on the dashboard; the engine's name is the parameter."""
    engine = request.param
    if not _engine_launchable(playwright, engine):
        pytest.skip(f"playwright {engine} build not installed (run: uv run playwright install {engine})")
    browser = getattr(playwright, engine).launch(headless=True)
    context = browser.new_context(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=1, locale="es-ES")
    context.add_init_script("try { localStorage.setItem('wt_changelog_version', %s); } catch (e) {}" % json.dumps(_changelog_version()))
    context.route("**/*", _local_only(temp_dashboard_url))
    page = context.new_page()
    state = EnginePage(engine, page)
    page.on("pageerror", lambda exc: state.errors.append(str(exc)[:300]))
    try:
        page.goto(temp_dashboard_url, wait_until="domcontentloaded")
        page.wait_for_selector("#dashboard-tabs a.nav-link", timeout=30_000)
        yield state
    finally:
        context.close()
        browser.close()


# --- the actions ----------------------------------------------------------------------------------


def _settle(page: Page) -> None:
    """Wait for the network to be idle and for Dash to finish its callbacks (bounded: a quiet page is enough)."""
    try:
        page.wait_for_load_state("networkidle", timeout=8_000)
    except PlaywrightError:
        pass
    try:
        page.wait_for_function("() => !document.querySelector('._dash-loading')", timeout=15_000)
    except PlaywrightError:
        pass


def _painted(page: Page) -> None:
    """Let two frames pass: the renderer has applied the answer and drawn it (WebKit applies it a little after the answer starts)."""
    page.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")


def _click_callback(page: Page, selector: str) -> None:
    """Click an element that fires a Dash callback, and wait for that answer to be drawn."""
    with page.expect_response(lambda response: DASH_CALLBACK in response.url, timeout=30_000) as answer:
        page.locator(selector).first.click()
    answer.value.body()  # the whole answer, not only its first bytes
    _settle(page)
    _painted(page)


def _dismiss_modal(page: Page) -> None:
    """Close the «Novedades» modal should it have opened by itself: nothing behind its backdrop can be clicked."""
    if page.locator(".modal.show").count():
        page.locator(".modal.show .btn-close").first.click()
        page.wait_for_selector(".modal.show", state="hidden", timeout=10_000)


def _open_tab(page: Page, tab_id: str, wait_for: str) -> None:
    """Click a link of the tab bar and wait for the tab's content to be rendered."""
    _click_callback(page, f'#dashboard-tabs a.nav-link[id$="-tab-tab-{tab_id}"]')
    page.wait_for_selector(wait_for, timeout=30_000)
    _dismiss_modal(page)


def _choose_view(page: Page, view: str) -> None:
    """Pick one of Valencia's views (list, calendar, for_you, map) through the label of its radio button."""
    _click_callback(page, f'label.btn[for$="_valencia-view_input_{view}"]')


def _class_of(page: Page, selector: str) -> str:
    return page.locator(selector).first.get_attribute("class") or ""


def _text(page: Page, selector: str) -> str:
    """textContent, never innerText: content-visibility empties innerText off-screen."""
    return page.locator(selector).first.text_content() or ""


def _names(page: Page) -> list[str]:
    """The names on the «Precios» cards, as textContent."""
    return [name.strip() for name in page.locator("#price-watch-results .pw-card h5").all_text_contents()]


# --- the specs ------------------------------------------------------------------------------------

CALENDAR_COLUMNS = "() => new Set(Array.from(document.querySelectorAll('#valencia-cal-grid .valencia-cal-day')).map((cell) => Math.round(cell.getBoundingClientRect().left))).size"


def test_valencia_four_views(engine_page: EnginePage) -> None:
    """The list, the calendar, «Para ti» and the map view open and show what they must, without an uncaught exception."""
    page = engine_page.page
    _open_tab(page, "valencia", "#valencia-results table tbody tr")
    assert page.locator("#valencia-results table tbody tr").count() == EVENTS

    _choose_view(page, "calendar")
    page.wait_for_selector("#valencia-cal-grid .valencia-cal-day", timeout=15_000)
    assert page.evaluate(CALENDAR_COLUMNS) == 7, "the month keeps its seven columns on a phone"
    assert page.locator("#valencia-cal-grid .valencia-cal-title, #valencia-cal-grid .valencia-cal-dot").count() > 0

    _choose_view(page, "for_you")
    page.wait_for_selector("#tab-content button[data-wt-pick]", timeout=15_000)
    assert "Para ti" in _text(page, "#valencia-results .alert")
    assert page.locator('#tab-content button[data-wt-pick="categories"]').count() == len(CATEGORIES)

    _choose_view(page, "map")
    page.wait_for_selector("#valencia-map-col:not(.d-none)", timeout=15_000)
    # Leaflet is aborted on purpose: the view gives way to its notice, and the points are in the DOM all the same.
    page.wait_for_selector("#valencia-map-notice", state="visible", timeout=15_000)
    assert "d-none" in _class_of(page, "#valencia-map")
    assert page.locator("#valencia-map-points .valencia-point").count() == EVENTS
    _dismiss_modal(page)
    assert engine_page.errors == []


def test_precios_pager(engine_page: EnginePage) -> None:
    """«Precios» pages through its twelve products with next and previous, on the server, in each engine."""
    page = engine_page.page
    _open_tab(page, "price-watch", "#price-watch-results .pw-card")
    assert _names(page) == [f"Producto {number}" for number in range(PRECIOS_PER_PAGE)]
    assert page.locator("#price-watch-pager").is_visible()

    _click_callback(page, "#price-watch-next")
    assert _names(page) == [f"Producto {number}" for number in range(PRECIOS_PER_PAGE, PRECIOS_PRODUCTS)]
    assert page.locator("#price-watch-next").is_disabled()
    assert page.locator("#price-watch-prev").is_enabled()

    _click_callback(page, "#price-watch-prev")
    assert _names(page) == [f"Producto {number}" for number in range(PRECIOS_PER_PAGE)]
    _dismiss_modal(page)
    assert engine_page.errors == []
