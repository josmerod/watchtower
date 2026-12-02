"""The Precios tab (T-145): the grid of watched products, the card of what is under target, the search, the pager
and the empty states.

The data files are written under tmp_path and the tab's ``get_data_path`` is pointed there, so nothing under the
real ``data/`` is read. The callbacks are called the way the browser calls them: POST /_dash-update-component on a
Dash app through Flask's test client.
"""

import json
import re
from pathlib import Path
from typing import Any

import dash
import dash_bootstrap_components as dbc
import pytest
from dash import dash_table, dcc, html

from src.web.dashboard.components import price_watch_tab as tab

DAY, BEFORE = "2026-12-01", "2026-11-30"
PRODUCTS_FILE = Path("price_watch") / "products.json"
SNAPSHOT_FILE = Path("price_watch") / "price_watch_latest.json"
HEAVY = (dcc.Graph, dash_table.DataTable, dbc.Table, html.Table)  # what the stylesheet skips a card for


def row(product_id: str, name: str, platform: str, price: float | None, target: float, **extra: Any) -> dict[str, Any]:
    """One row of the snapshot as the ETL writes it."""
    labels = {"amazon": "Amazon (camelcamelcamel)", "chollometro": "Chollometro", "shopmania": "ShopMania"}
    base = {
        "product_id": product_id,
        "name": name,
        "condition": "new",
        "target_price": target,
        "currency": "EUR",
        "platform": platform,
        "platform_label": labels[platform],
        "price": price,
        "previous_price": None,
        "lowest_ever": price,
        "date": DAY,
        "checked_at": "2026-12-01T06:13:04+00:00",
        "url": f"https://{platform}.test/{product_id}",
        "title": None,
        "under_target": price is not None and price <= target,
        "source_lowest": None,
        "detail": "",
    }
    return {**base, **extra}


ROWS = [
    row("mx-keys-s", "Logitech MX Keys S", "chollometro", 79.99, 80.0, detail="309,57° · Amazon", title="Logitech MX Keys S Teclado inalámbrico", url="https://www.chollometro.test/ofertas/mx-keys-s-2090409"),
    row("mx-keys-s", "Logitech MX Keys S", "amazon", 29.99, 80.0, lowest_ever=24.99, detail="Terceros (nuevo) · visto 2025-06-29", url="https://camel.test/product/B0BJTZKLVF"),
    row("m705", "Logitech M705", "shopmania", 35.0, 40.0, detail="droitek.com · En stock", title="Raton Logitech 910001949"),
    row("k120", "Logitech K120", "shopmania", None, 20.0, previous_price=17.0, lowest_ever=17.0, detail="Sin resultados en ShopMania"),
]
HISTORY = {
    "mx-keys-s": [("2026-11-27", "chollometro", 89.99), (BEFORE, "chollometro", 84.99), (BEFORE, "amazon", 34.99), (DAY, "chollometro", 79.99), (DAY, "amazon", 29.99)],
    "m705": [(BEFORE, "shopmania", 38.0), (DAY, "shopmania", 35.0)],
}
SNAPSHOT = {"generated_at": "2026-12-01T06:13:13+00:00", "products": 3, "rows": ROWS}


# --- reading a layout and a callback's answer ---


def walk(component: Any):
    yield component
    children = getattr(component, "children", None)
    if isinstance(children, (list, tuple)):
        for child in children:
            if child is not None:
                yield from walk(child)
    elif children is not None and not isinstance(children, str):
        yield from walk(children)


def by_id(layout: Any, ident: str) -> Any:
    return next(component for component in walk(layout) if getattr(component, "id", None) == ident)


def texts_of(component: Any) -> list[str]:
    if isinstance(component, str):
        return [component]
    children = getattr(component, "children", None)
    if isinstance(children, (list, tuple)):
        return [piece for child in children if child is not None for piece in texts_of(child)]
    return texts_of(children) if children is not None else []


def oneline(pieces: list[str]) -> str:
    return re.sub(r"(?<=\S) {2,}(?=\S)", " ", re.sub(r"\s+([,.;:?!])", r"\1", " ".join(pieces)))


def texts(component: Any) -> str:
    return oneline(texts_of(component))


def response_texts(payload: Any) -> list[str]:
    if isinstance(payload, list):
        return [piece for item in payload for piece in response_texts(item)]
    if isinstance(payload, dict):
        return response_texts(payload.get("props", {}).get("children"))
    return [payload] if isinstance(payload, str) else []


def walk_payload(payload: Any):
    """Every serialized component of a callback's answer, depth first."""
    if isinstance(payload, list):
        for item in payload:
            yield from walk_payload(item)
    elif isinstance(payload, dict):
        yield payload
        yield from walk_payload(payload.get("props", {}).get("children"))


def links_of(layout: Any) -> list[str]:
    return [component.href for component in walk(layout) if getattr(component, "href", None)]


# --- the files, under tmp_path ---


def write(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def point_at(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setattr(tab, "get_data_path", lambda *parts: str(root / "data" / Path(*parts)))


def seed(root: Path, snapshot: Any = SNAPSHOT, history: dict | None = HISTORY, with_list: bool = True) -> Path:
    if with_list:
        write(root / "data" / PRODUCTS_FILE, {"products": []})
    if snapshot is not None:
        write(root / "data" / SNAPSHOT_FILE, snapshot)
    for product_id, lines in (history or {}).items():
        write(root / "data" / "price_watch" / "history" / f"{product_id}.json", "".join(json.dumps({"date": d, "platform": p, "price": p_, "currency": "EUR"}) + "\n" for d, p, p_ in lines))
    return root


@pytest.fixture()
def data_dir(tmp_path, monkeypatch) -> Path:
    point_at(monkeypatch, seed(tmp_path))
    return tmp_path


def many(n: int) -> dict[str, Any]:
    """A snapshot of ``n`` products, one platform each, the odd ones under target."""
    return {"generated_at": "2026-12-01T06:13:13+00:00", "products": n, "rows": [row(f"p-{i}", f"Producto {i}", "shopmania", 10.0 + i, 15.0 if i % 2 else 5.0) for i in range(n)]}


def app_of(layout: Any) -> dash.Dash:
    app = dash.Dash("test-price-watch-tab", external_stylesheets=[dbc.themes.BOOTSTRAP])
    app.layout = layout
    tab.register_price_watch_callbacks(app)
    return app


def main_callback(app: dash.Dash) -> dict[str, Any]:
    """The callback that redraws the page. It has four outputs, so Dash writes its output string as ``..a...b...c...d``."""
    return next(cb for cb in app._callback_list if "price-watch-results.children" in cb["output"])


def call(app: dash.Dash, *, search: str | None = None, prev: int | None = None, next: int | None = None, page: int = 1) -> dict[str, Any]:
    """Change the search box or click a pager button the way the browser does; the whole answer."""
    callback = main_callback(app)
    inputs = [
        {"id": "price-watch-search", "property": "value", "value": search},
        {"id": "price-watch-prev", "property": "n_clicks", "value": prev},
        {"id": "price-watch-next", "property": "n_clicks", "value": next},
    ]
    changed = ["price-watch-search.value"] if search is not None else ["price-watch-prev.n_clicks" if prev is not None else "price-watch-next.n_clicks"]
    body = {
        "output": callback["output"],
        "outputs": [{"id": ident, "property": prop} for ident, prop in (("price-watch-results", "children"), ("price-watch-pager", "children"), ("price-watch-page", "data"), ("price-watch-pager", "hidden"))],
        "inputs": inputs,
        "state": [{"id": "price-watch-page", "property": "data", "value": page}],
        "changedPropIds": changed,
    }
    response = app.server.test_client().post("/_dash-update-component", json=body)
    assert response.status_code == 200, response.get_data(as_text=True)[-800:]
    return response.get_json()["response"]


def answer_text(answer: dict[str, Any], ident: str) -> str:
    return oneline(response_texts(answer[ident]["children"]))


# --- the layout, as drawn when the tab is opened ---


class TestLayout:
    def test_one_card_per_product_with_its_name_linked_to_the_best_offer_and_its_target(self, data_dir: Path):
        view = tab.render_price_watch_tab()
        cards = [component for component in walk(view) if "pw-card" in (getattr(component, "className", None) or "")]
        assert len(cards) == 3
        assert texts(cards[0]).startswith("Logitech MX Keys S")
        assert "objetivo 80,00 €" in texts(cards[0])
        assert "https://camel.test/product/B0BJTZKLVF" in links_of(cards[0])  # the name links to the cheapest offer
        assert "Bajo objetivo" in texts(cards[0])
        assert "Bajo objetivo" not in texts(cards[2])

    def test_every_platform_line_shows_price_date_distance_lowest_and_its_history(self, data_dir: Path):
        view = tab.render_price_watch_tab()
        lines = [component for component in walk(view) if "pw-platform" in (getattr(component, "className", None) or "")]
        assert len(lines) == 4
        chollo, camel = texts(lines[0]), texts(lines[1])
        assert "Chollometro" in chollo and "79,99 €" in chollo and "1 dic" in chollo and "0,01 € por debajo" in chollo and "mín. 79,99 €" in chollo and "309,57° · Amazon" in chollo
        assert "Amazon (camelcamelcamel)" in camel and "29,99 €" in camel and "50,01 € por debajo" in camel and "mín. 24,99 €" in camel
        above = next(line for line in lines if "35,00 €" in texts(line))
        assert "5,00 € por debajo" in texts(above)
        none = texts(lines[3])
        assert "Sin precio" in none and "Sin resultados en ShopMania" in none
        # The history of Chollometro: 89,99 → 84,99 → 79,99 over three days as three bars that get shorter, the target as a
        # dashed line, green only for the bar under it; each bar tells its day and price
        spark = next(component for component in walk(lines[0]) if getattr(component, "className", None) == "pw-spark")
        bars = [component for component in walk(spark) if "pw-spark-bar" in (getattr(component, "className", None) or "")]
        heights = [int(component.style["height"][:-2]) for component in bars]
        assert len(bars) == 3 and heights[0] > heights[1] > heights[2]
        assert [component.className for component in bars] == [
            "pw-spark-bar border-secondary",
            "pw-spark-bar border-secondary",
            "pw-spark-bar border-success",
        ]  # a left border in the utility's colour: a background never shows in this dashboard
        assert {component.style["borderLeft"] for component in bars} == {"8px solid"}
        assert [component.title for component in bars] == ["27 nov: 89,99 €", "30 nov: 84,99 €", "1 dic: 79,99 €"]
        target = next(component for component in walk(spark) if getattr(component, "className", None) == "pw-spark-target border-secondary")
        bottom = float(spark.style["height"][:-2])
        assert bottom - heights[1] < float(target.style["top"][:-2]) < bottom - heights[2]  # the line runs between the bar above it and the one under it
        assert target.style["borderTop"] == "1px dashed"
        month = tab.sparkline([(f"2026-11-{day:02d}", 10.0 + day) for day in range(1, 31)], 40.0)
        month_bars = [component for component in walk(month) if "pw-spark-bar" in (getattr(component, "className", None) or "")]
        assert len(month_bars) == 30 and {component.style["borderLeft"] for component in month_bars} == {"3px solid"}  # a full month: thinner bars
        assert "https://www.chollometro.test/ofertas/mx-keys-s-2090409" in links_of(lines[0])
        assert tab.sparkline([("2026-12-01", 10.0)], 9.0).className == "pw-spark-empty"  # one day: no history yet
        assert "pw-spark-empty" in [getattr(component, "className", None) for component in walk(lines[3])]  # never a price: nothing to draw

    def test_a_price_above_the_target_says_how_far_it_is(self, data_dir: Path):
        snapshot = {"generated_at": SNAPSHOT["generated_at"], "products": 1, "rows": [row("k120", "Logitech K120", "shopmania", 22.5, 20.0)]}
        point_at(pytest.MonkeyPatch(), seed(data_dir / "above", snapshot=snapshot, history={}))
        line = next(component for component in walk(tab.render_price_watch_tab()) if "pw-platform" in (getattr(component, "className", None) or ""))
        assert "a 2,50 € del objetivo" in texts(line) and "mín. 22,50 €" in texts(line)

    def test_the_card_on_top_names_what_is_under_target(self, data_dir: Path):
        card = by_id(tab.render_price_watch_tab(), "price-watch-under")
        text = texts(card)
        assert text.startswith("2 productos por debajo de su objetivo")
        assert "Logitech MX Keys S" in text and "29,99 €" in text and "en Amazon (camelcamelcamel)" in text and "(objetivo 80,00 €)" in text  # the cheapest platform under target
        assert "Logitech M705" in text and "35,00 €" in text and "en ShopMania" in text
        assert "K120" not in text and "79,99 €" not in text

    def test_with_nothing_under_target_the_card_says_so_quietly(self, data_dir: Path):
        snapshot = {"generated_at": SNAPSHOT["generated_at"], "products": 1, "rows": [row("k120", "Logitech K120", "shopmania", 22.5, 20.0)]}
        point_at(pytest.MonkeyPatch(), seed(data_dir / "none", snapshot=snapshot, history={}))
        assert texts(by_id(tab.render_price_watch_tab(), "price-watch-under")) == "Nada por debajo del objetivo ahora mismo."

    def test_a_long_list_of_products_under_target_folds_after_the_first_five(self, data_dir: Path):
        """T-257: the card on top named every product under target, and a long one pushed the cards off the first screen."""
        rows = [row(f"p-{i}", f"Producto {i}", "shopmania", 10.0, 20.0) for i in range(7)]
        point_at(pytest.MonkeyPatch(), seed(data_dir / "fold", snapshot={"generated_at": SNAPSHOT["generated_at"], "products": 7, "rows": rows}, history={}))
        card = by_id(tab.render_price_watch_tab(), "price-watch-under")
        (fold,) = [component for component in walk(card) if isinstance(component, html.Details)]
        shown, folded = [component for component in walk(card) if isinstance(component, html.Ul)]
        assert texts(card).startswith("7 productos por debajo de su objetivo")
        assert [texts(item) for item in shown.children] == [f"Producto {i} · 10,00 € en ShopMania (objetivo 20,00 €)" for i in range(5)]  # the five first, in the order of the list
        assert getattr(fold, "open", None) is not True  # closed until the user opens it: the page's own fold, with no callback behind it
        assert texts(fold.children[0]) == "Ver los otros 2 productos"
        assert [texts(item) for item in folded.children] == [f"Producto {i} · 10,00 € en ShopMania (objetivo 20,00 €)" for i in (5, 6)]
        assert len(links_of(card)) == 7  # every product stays one click away

    def test_five_or_fewer_products_under_target_are_all_named_without_a_fold(self, data_dir: Path):
        rows = [row(f"p-{i}", f"Producto {i}", "shopmania", 10.0, 20.0) for i in range(5)]
        point_at(pytest.MonkeyPatch(), seed(data_dir / "five", snapshot={"generated_at": SNAPSHOT["generated_at"], "products": 5, "rows": rows}, history={}))
        card = by_id(tab.render_price_watch_tab(), "price-watch-under")
        assert len(links_of(card)) == 5 and not [component for component in walk(card) if isinstance(component, html.Details)]

    def test_the_search_box_the_page_store_and_the_footer(self, data_dir: Path):
        view = tab.render_price_watch_tab()
        assert by_id(view, "price-watch-search").placeholder == "Buscar en Precios…"
        assert by_id(view, "price-watch-search-clear").children == "×"
        assert by_id(view, "price-watch-page").data == 1
        assert by_id(view, "price-watch-pager").hidden is True  # one page: the pager is hidden, not absent
        assert "Mostrando 3 de 3 · Página 1 de 1" in texts(by_id(view, "price-watch-pager").children)  # the shared bar: buttons and count
        assert "Anterior" in texts(by_id(view, "price-watch-pager").children) and "Siguiente" in texts(by_id(view, "price-watch-pager").children)
        assert "Última lectura: 1 dic 2026 06:13 UTC" in texts(view)

    def test_a_long_list_is_paginated(self, data_dir: Path):
        point_at(pytest.MonkeyPatch(), seed(data_dir / "many", snapshot=many(12), history={}))
        view = tab.render_price_watch_tab()
        pager = by_id(view, "price-watch-pager")
        assert pager.hidden is False
        assert "Mostrando 8 de 12 · Página 1 de 2" in texts(pager.children)
        assert len([component for component in walk(view) if "pw-card" in (getattr(component, "className", None) or "")]) == 8


    def test_the_cards_are_never_skipped_by_the_performance_guard(self, data_dir: Path):
        # The stylesheet skips an off-screen card that holds a table, a plot or a map and stands 720 px in its place; one that holds none
        # is drawn with the page (T-315; T-266 had opted these out inline). A few lines tall, they must hold nothing heavy: a table in
        # one would put it back under the guard, and on a phone the page collapsed by 4600 px at the first scroll to the pager.
        cards = [component for component in walk(tab.render_price_watch_tab()) if isinstance(component, dbc.Card)]
        assert cards and not [node for card in cards for node in walk(card) if isinstance(node, HEAVY)]


class TestEmptyState:
    def test_without_the_products_list_the_tab_says_where_it_goes_and_its_shape(self, tmp_path, monkeypatch):
        point_at(monkeypatch, seed(tmp_path, with_list=False))  # even with an old snapshot: the list decides
        text = texts(tab.render_price_watch_tab())
        assert "data/price_watch/products.json" in text
        assert "src/etl/price_watch/products.example.json" in text
        for word in ("products", "id", "name", "target_price", "currency", "platforms"):
            assert word in text
        assert by_id(tab.render_price_watch_tab(), "price-watch-search").placeholder == "Buscar en Precios…"  # the shell stays, so the callbacks find their inputs

    def test_with_the_list_and_nothing_read_yet(self, tmp_path, monkeypatch):
        point_at(monkeypatch, seed(tmp_path, snapshot=None))
        assert "Aún sin datos" in texts(tab.render_price_watch_tab())


# --- the callbacks, through Flask's test client ---


class TestCallback:
    def test_the_search_keeps_the_products_that_match_and_starts_over(self, data_dir: Path):
        point_at(pytest.MonkeyPatch(), seed(data_dir / "many", snapshot=many(12), history={}))
        app = app_of(tab.render_price_watch_tab())
        answer = call(app, search="11", page=2)  # "Producto 11" alone
        assert "Producto 11" in answer_text(answer, "price-watch-results") and "Producto 1 " not in answer_text(answer, "price-watch-results").replace("Producto 11", "")
        assert answer["price-watch-page"]["data"] == 1  # a new search starts from the first page
        assert "Mostrando 1 de 1 · Página 1 de 1" in answer_text(answer, "price-watch-pager")

    def test_the_search_looks_at_the_platform_and_the_offer_too(self, data_dir: Path):
        app = app_of(tab.render_price_watch_tab())
        assert "Logitech MX Keys S" in answer_text(call(app, search="camel"), "price-watch-results")
        assert "Logitech M705" in answer_text(call(app, search="droitek"), "price-watch-results")
        assert "Logitech M705" not in answer_text(call(app, search="mx keys"), "price-watch-results")

    def test_a_search_that_matches_nothing_says_so(self, data_dir: Path):
        app = app_of(tab.render_price_watch_tab())
        answer = call(app, search="zzz")
        assert answer_text(answer, "price-watch-results") == "Sin datos."

    def test_the_search_marks_the_match_inside_the_name(self, data_dir: Path):
        app = app_of(tab.render_price_watch_tab())
        answer = call(app, search="MX keys")  # case-insensitive
        marks = [piece for piece in walk_payload(answer["price-watch-results"]["children"]) if piece.get("type") == "Mark"]
        assert [mark["props"]["children"] for mark in marks] == ["MX Keys"]

    def test_the_pager_moves_one_page_and_back(self, data_dir: Path):
        point_at(pytest.MonkeyPatch(), seed(data_dir / "many", snapshot=many(12), history={}))
        app = app_of(tab.render_price_watch_tab())
        second = call(app, next=1, page=1)
        assert "Mostrando 4 de 12 · Página 2 de 2" in answer_text(second, "price-watch-pager")
        assert "Producto 8" in answer_text(second, "price-watch-results") and "Producto 7" not in answer_text(second, "price-watch-results")
        assert second["price-watch-page"]["data"] == 2
        first = call(app, prev=1, page=2)
        assert first["price-watch-page"]["data"] == 1 and "Producto 0" in answer_text(first, "price-watch-results")

    def test_the_pager_bar_hides_again_when_the_search_fits_one_page(self, data_dir: Path):
        point_at(pytest.MonkeyPatch(), seed(data_dir / "many", snapshot=many(12), history={}))
        app = app_of(tab.render_price_watch_tab())

        assert call(app, search="producto")["price-watch-pager"]["hidden"] is False  # every product matches: two pages
        assert call(app, search="11", page=2)["price-watch-pager"]["hidden"] is True  # one product: the bar goes, not just its buttons (T-254)
        assert call(app, search="zzz")["price-watch-pager"]["hidden"] is True
        assert call(app, next=1, page=2)["price-watch-pager"]["hidden"] is False  # and it comes back with a second page

    def test_the_clear_button_empties_the_search_box(self, data_dir: Path):
        app = app_of(tab.render_price_watch_tab())
        callback = next(cb for cb in app._callback_list if cb["output"].startswith("price-watch-search.value"))  # a duplicate output: Dash adds a hash
        body = {
            "output": callback["output"],
            "outputs": {"id": "price-watch-search", "property": "value"},
            "inputs": [{"id": "price-watch-search-clear", "property": "n_clicks", "value": 3}],
            "state": [],
            "changedPropIds": ["price-watch-search-clear.n_clicks"],
        }
        response = app.server.test_client().post("/_dash-update-component", json=body)
        assert response.get_json()["response"]["price-watch-search"]["value"] == ""


class TestWiring:
    def test_the_tab_is_in_the_nav_drawn_lazily_with_its_callback(self):
        from src.web.dashboard import app as dashboard_app

        assert dashboard_app._TAB_RENDERERS["tab-price-watch"] is tab.render_price_watch_tab
        layout = dashboard_app.app.layout
        nav = next(component for component in walk(layout() if callable(layout) else layout) if isinstance(component, dbc.Tabs) and any(getattr(t, "tab_id", None) == "tab-price-watch" for t in component.children))
        assert next(t for t in nav.children if t.tab_id == "tab-price-watch").label == "🏷️ Precios"
        assert main_callback(dashboard_app.app)["prevent_initial_call"] is True


class TestEmptyStateCallbacks:
    def test_without_the_products_list_a_search_leaves_the_instructions_alone(self, tmp_path, monkeypatch):
        point_at(monkeypatch, seed(tmp_path, with_list=False))
        answer = call(app_of(tab.render_price_watch_tab()), search="zzz")
        assert all(value == {"_dash_no_update": "_dash_no_update"} for value in answer.values()), answer  # Dash on the wire for ``dash.no_update``
