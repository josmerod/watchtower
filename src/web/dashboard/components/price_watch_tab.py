"""Precios: the products of the price watch, what they cost and how far they are from their target (T-145).

The tab reads what ``src/etl/price_watch/price_watch_etl.py`` writes under ``data/price_watch/``:
``price_watch_latest.json`` (one row per product and platform, ``src.models.price_watch.PriceRow``) and
``history/<product id>.json`` (the daily readings). The history is drawn as a row of thin bars built here, not as
a Plotly graph: the file holds one point a day, and a graph object per product and platform would be a heavy
payload for a handful of numbers. The card on top names what is under target; the search box and the pager are the
shared ones. Without the user's list (``products.json``, which the tab only checks for, never reads) the tab says
where the file goes and what it looks like.

Like Cine, the layout is drawn when the tab is selected and one callback redraws it for the search box and the
pager (Single Callback Pattern, ``prevent_initial_call=True``).

The tab is private (T-251, decision of the user of 2026-12-01): it shows what the user watches and what it costs, so
the public page leaves it out of the bar (``src/web/dashboard/visibility.py``) and its callbacks answer nothing to a
request that came through the public hostname.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import dash
import dash_bootstrap_components as dbc
from dash import Dash, Input, Output, State, dcc, html
from dash.exceptions import PreventUpdate

from src.alerts.rules_store import format_amount
from src.exceptions.base import error_frames, error_text
from src.utils.datetime_utils import in_utc, read_stamp
from src.utils.logging import get_logger
from src.web.dashboard.components.shared.cache import read_text
from src.web.dashboard.components.shared.icons import icon
from src.web.dashboard.components.shared.table import paginate, pagination_controls
from src.web.dashboard.search_utils import create_search_input, filter_content, highlight_segments
from src.web.dashboard.utils import get_data_path
from src.web.dashboard.visibility import is_public_request

logger = get_logger(__name__)

PER_PAGE = 8  # products per page
SEARCH_DEBOUNCE_MS = 300  # the search runs on the server: wait for a pause in typing
SEARCH_ID = "price-watch-search"
RESULTS_ID, PAGER_ID, PAGE_ID, UNDER_ID = "price-watch-results", "price-watch-pager", "price-watch-page", "price-watch-under"
PREV_ID, NEXT_ID = "price-watch-prev", "price-watch-next"
PRODUCTS_PARTS = ("price_watch", "products.json")
SNAPSHOT_PARTS = ("price_watch", "price_watch_latest.json")
EXAMPLE_PATH = "src/etl/price_watch/products.example.json"
EXAMPLE_URL = "https://github.com/josmerod/watchtower/blob/main/src/etl/price_watch/products.example.json"
SEARCH_FIELDS = ["name", "search_terms"]
NO_DATA = "Sin datos."
NOT_READ_YET = "Aún sin datos: el primer ciclo tarda unos minutos."
NOTHING_UNDER = "Nada por debajo del objetivo ahora mismo."
UNDER_TITLE = "por debajo de su objetivo"
UNDER_SHOWN = 5  # products the card on top names at once; the rest wait under its fold (T-257)
MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
EXAMPLE = """{
  "products": [
    {
      "id": "dji-osmo-pocket-3",
      "name": "DJI Osmo Pocket 3",
      "condition": "either",
      "target_price": 450.0,
      "currency": "EUR",
      "platforms": {"chollometro": "osmo pocket 3", "amazon": "B0F1TNQH61"}
    }
  ]
}"""  # the second product of products.example.json, as the ETL reads it


# --- the files ---


def _read_json(parts: tuple[str, ...]) -> Any | None:
    """What ``data/<parts>`` holds; None when it is missing or unreadable."""
    try:
        return json.loads(read_text(get_data_path(*parts)))
    except (OSError, ValueError) as exc:
        logger.debug(f"Precios: could not read {'/'.join(parts)} ({type(exc).__name__})")
        return None


def has_products_list() -> bool:
    """Whether the user's list is there. The tab never reads it: the snapshot holds what it has to show."""
    return Path(get_data_path(*PRODUCTS_PARTS)).is_file()


def load_snapshot() -> dict[str, Any] | None:
    """The last snapshot of the ETL with at least its ``rows``; None when there is none yet."""
    snapshot = _read_json(SNAPSHOT_PARTS)
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("rows"), list):
        return None
    return snapshot


def load_history(product_id: str) -> list[dict[str, Any]]:
    """The readings of one product, as the ETL appends them (skipping damaged lines)."""
    try:
        text = read_text(get_data_path("price_watch", "history", f"{product_id}.json"))
    except OSError:
        return []
    readings = []
    for line in text.splitlines():
        try:
            reading = json.loads(line)
        except ValueError:
            continue
        if isinstance(reading, dict) and isinstance(reading.get("price"), (int, float)):
            readings.append(reading)
    return readings


def daily_prices(readings: list[dict[str, Any]], platform: str) -> list[tuple[str, float]]:
    """One ``(day, price)`` per day for ``platform``, oldest first: the lowest of the day's readings."""
    by_day: dict[str, float] = {}
    for reading in readings:
        if reading.get("platform") == platform:
            day = str(reading.get("date"))
            by_day[day] = min(float(reading["price"]), by_day.get(day, float("inf")))
    return [(day, by_day[day]) for day in sorted(by_day)]


# --- shaping the products ---


def products_from(snapshot: dict[str, Any] | None) -> list[dict[str, Any]]:
    """One record per product of the snapshot, its rows in order and its daily prices per platform.

    ``search_terms`` gathers what the search box may match: the platform labels, the offers' names and details.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in (snapshot or {}).get("rows") or []:
        if isinstance(row, dict) and row.get("product_id"):
            grouped.setdefault(str(row["product_id"]), []).append(row)
    products = []
    for product_id, rows in grouped.items():
        first = rows[0]
        history = {str(row.get("platform")): daily_prices(load_history(product_id), str(row.get("platform"))) for row in rows}
        terms = [
            str(first.get("name") or ""),
            *(str(row.get("platform_label") or row.get("platform") or "") for row in rows),
            *(str(row.get("title") or "") for row in rows),
            *(str(row.get("detail") or "") for row in rows),
        ]
        products.append(
            {
                "id": product_id,
                "name": str(first.get("name") or product_id),
                "target_price": first.get("target_price"),
                "currency": str(first.get("currency") or "EUR"),
                "rows": rows,
                "history": history,
                "search_terms": " ".join(terms),
            }
        )
    return products


def best_row(rows: list[dict[str, Any]], under_only: bool = False) -> dict[str, Any] | None:
    """The row with the smallest price among ``rows``; None when none has a price (or none under target)."""
    priced = [row for row in rows if isinstance(row.get("price"), (int, float)) and (not under_only or row.get("under_target"))]
    return min(priced, key=lambda row: float(row["price"])) if priced else None


def is_under(row: dict[str, Any]) -> bool:
    return bool(row.get("under_target")) and isinstance(row.get("price"), (int, float))


# --- text ---


def short_day(day: str) -> str:
    """``2026-12-01`` as the tab writes it: ``1 dic``; the text as it came when it is not a day."""
    try:
        moment = datetime.strptime(str(day)[:10], "%Y-%m-%d")
    except ValueError:
        return str(day)
    return f"{moment.day} {MONTHS[moment.month - 1]}"


def read_moment(stamp: Any) -> datetime | None:
    """The ``generated_at`` of the snapshot as an aware moment in UTC; ``None`` when it names no instant.

    ``read_stamp()`` answers the instant whichever way the file says it (T-409, T-428), and the footer prints the clock of UTC.
    """
    try:
        moment = read_stamp(stamp)
    except (TypeError, ValueError):
        return None
    return in_utc(moment)


def footer_text(snapshot: dict[str, Any] | None, products: list[dict[str, Any]]) -> str:
    """When the prices were read and how many things are watched."""
    moment = read_moment((snapshot or {}).get("generated_at"))
    when = f"{short_day(moment.date().isoformat())} {moment.year} {moment:%H:%M} UTC" if moment else "momento desconocido"
    platforms = sum(len(product["rows"]) for product in products)
    return f"Última lectura: {when} · {len(products)} {'producto' if len(products) == 1 else 'productos'} · {platforms} {'plataforma' if platforms == 1 else 'plataformas'}"


def distance_text(price: float, target: float, currency: str = "EUR") -> str:
    """How far a price is from its target: ``0,01 € por debajo`` or ``a 2,50 € del objetivo``."""
    gap = round(float(price) - float(target), 2)
    if gap <= 0:
        return f"{format_amount(-gap, currency)} por debajo"
    return f"a {format_amount(gap, currency)} del objetivo"


# --- the pieces of the page ---


SPARK_DAYS = 30  # the small history shows the last month of readings
SPARK_WIDTH, SPARK_HEIGHT = 120, 28
BAR_WIDTH = 8  # px; thinner when the month is full


def sparkline(points: list[tuple[str, float]], target: float | None, currency: str = "EUR", width: int = SPARK_WIDTH, height: int = SPARK_HEIGHT) -> html.Div:
    """The daily prices as a row of thin bars with the target as a dashed line over them; a bar under it is green.

    Each bar is a left border, never a background: the dashboard's stylesheet paints every background the page
    colour with ``!important``, and only the ``border-*`` utilities survive it. Every bar carries its day and
    price as a tooltip. Built with the HTML components alone (Dash ships no SVG component) and not as a Plotly
    graph, which would be a heavy payload for a handful of numbers per product and platform. Fewer than two
    points draw nothing: one day is not a history yet.
    """
    shown = points[-SPARK_DAYS:]
    if len(shown) < 2:
        return html.Div(className="pw-spark-empty")
    prices = [price for _, price in shown]
    lowest, highest = min(prices), max(prices)
    if target is not None:
        lowest, highest = min(lowest, target), max(highest, target)
    span = (highest - lowest) or 1.0

    def height_of(value: float) -> int:
        return 2 + round((value - lowest) / span * (height - 6))

    bar_width = max(1, min(BAR_WIDTH, (width - len(shown) + 1) // len(shown)))
    bars = [
        html.Div(
            title=f"{short_day(day)}: {format_amount(price, currency)}",
            className="pw-spark-bar border-success" if target is not None and price <= target else "pw-spark-bar border-secondary",
            style={"flex": "1 1 0", "height": f"{height_of(price)}px", "borderLeft": f"{bar_width}px solid"},
        )
        for day, price in shown
    ]
    line = (
        html.Div(className="pw-spark-target border-secondary", style={"position": "absolute", "left": 0, "right": 0, "top": f"{height - 2 - height_of(target)}px", "borderTop": "1px dashed"})
        if target is not None
        else None
    )
    return html.Div(
        [*bars, line], className="pw-spark", style={"position": "relative", "display": "flex", "alignItems": "flex-end", "gap": "1px", "width": f"{width}px", "height": f"{height}px", "flex": "0 0 auto"}
    )


def _link(children: Any, href: str | None, className: str = "") -> Any:
    """An external link when there is an address; the text alone otherwise."""
    if not href:
        return html.Span(children, className=className)
    return html.A(children, href=href, target="_blank", rel="noopener noreferrer", className=className)


def platform_block(row: dict[str, Any], product: dict[str, Any]) -> html.Div:
    """One platform of a product: its price (a link to the offer), the day, the offer's detail, the distance to
    the target, the lowest ever and the line of its history."""
    currency = str(row.get("currency") or product["currency"])
    price = row.get("price")
    detail = str(row.get("detail") or "")
    day = short_day(str(row.get("date") or ""))
    if isinstance(price, (int, float)):
        shown = _link(format_amount(float(price), currency), row.get("url"), "pw-price")
        # The distance is a component of its own so that a price under the target reads green.
        facts: list[Any] = [html.Span(distance_text(float(price), float(product["target_price"]), currency), className="text-success fw-semibold" if is_under(row) else None)]
    else:
        shown, facts = html.Span("Sin precio", className="pw-price text-muted"), []
    lowest = row.get("lowest_ever")
    if isinstance(lowest, (int, float)):
        facts.append(f" · mín. {format_amount(float(lowest), currency)}")
    return html.Div(
        [
            html.Div(
                [
                    html.Div([shown, html.Span(str(row.get("platform_label") or row.get("platform") or ""), className="text-muted small ms-2")], className="d-flex align-items-baseline flex-wrap"),
                    html.Div(f"{day} · {detail}" if detail else day, className="small text-muted text-truncate"),
                    html.Div(facts, className="small") if facts else None,
                ],
                # The texts keep their natural width (up to 22rem) and grow: next to the line of history when both
                # fit, above it on a phone, where the line then goes under them.
                style={"flex": "1 1 auto", "minWidth": 0, "maxWidth": "22rem"},
            ),
            sparkline(product["history"].get(str(row.get("platform")), []), product["target_price"], currency),
        ],
        className="pw-platform d-flex flex-wrap align-items-end gap-3 me-4 mb-2",
    )


def product_card(product: dict[str, Any], query: str = "") -> dbc.Card:
    """One watched product: its name linked to its best offer, its target, a badge while under it, a line per platform."""
    best = best_row(product["rows"])
    under = best_row(product["rows"], under_only=True) is not None
    name = product["name"]
    title = _link(highlight_segments(name, query) if query else name, best.get("url") if best else None, "text-decoration-none")
    currency = product["currency"]
    return dbc.Card(
        [
            dbc.CardBody(
                [
                    html.Div(
                        [
                            html.H5(title, className="mb-0"),
                            dbc.Badge(f"objetivo {format_amount(float(product['target_price']), currency)}", color="secondary", className="ms-2"),
                            dbc.Badge("Bajo objetivo", color="success", className="ms-2") if under else None,
                        ],
                        className="d-flex flex-wrap align-items-center gap-2",
                    ),
                    html.Div([platform_block(row, product) for row in product["rows"]], className="d-flex flex-wrap mt-2"),
                ]
            )
        ],
        className="pw-card mb-3",
    )


def under_card(products: list[dict[str, Any]]) -> dbc.Card | html.P:
    """What is under target: the product, its best platform and price, against the target. Quiet when nothing is.

    The first ``UNDER_SHOWN`` are read at once; the rest wait under a fold of the page's own (``details``, so
    no callback and no request), and a long list no longer pushes the product cards out of the first screen (T-257).
    """
    under = [(product, row) for product in products for row in [best_row(product["rows"], under_only=True)] if row is not None]
    if not under:
        return html.P(NOTHING_UNDER, id=UNDER_ID, className="text-muted small mb-3")
    count = len(under)
    items = [
        html.Li(
            [
                _link(product["name"], row.get("url"), "text-decoration-none"),
                f" · {format_amount(float(row['price']), str(row.get('currency') or product['currency']))} en {row.get('platform_label') or row.get('platform')} (objetivo {format_amount(float(product['target_price']), product['currency'])})",
            ],
            className="mb-1",
        )
        for product, row in under
    ]
    rest = count - UNDER_SHOWN
    fold = (
        html.Details(
            [
                html.Summary(f"Ver {'el otro' if rest == 1 else f'los otros {rest}'} producto{'' if rest == 1 else 's'}", className="small text-success"),
                html.Ul(items[UNDER_SHOWN:], className="list-unstyled mb-0 mt-2"),
            ],
            className="mt-2",
        )
        if rest > 0
        else None
    )
    return dbc.Card(
        [
            dbc.CardBody(
                [
                    html.H6([icon("wallet", "me-2"), f"{count} {'producto' if count == 1 else 'productos'} {UNDER_TITLE}"], className="mb-2"),
                    html.Ul(items[:UNDER_SHOWN], className="list-unstyled mb-0"),
                    fold,
                ]
            )
        ],
        id=UNDER_ID,
        color="success",
        outline=True,
        className="mb-3",
    )


def _heading() -> list[Any]:
    """The title of the tab on one line, with what it shows; the same with and without products."""
    return [
        html.H3(["Precios", html.Span("Qué cuestan los productos que vigilas y a cuánto están de su objetivo.", className="text-muted ms-2", style={"fontSize": "0.9rem", "fontWeight": 400})], className="mb-2")
    ]


def _empty_state() -> dbc.Alert:
    """Without the user's list: where the file goes, what it looks like and where the example is."""
    return dbc.Alert(
        [
            html.H5("Aún no hay productos que vigilar", className="mb-2"),
            html.P(
                ["Crea ", html.Code("data/price_watch/products.json"), " en la raíz del proyecto con la lista de productos (está fuera del repositorio); el siguiente ciclo lee cada uno en sus plataformas."],
                className="mb-2",
            ),
            html.P(
                [
                    html.A(html.Code(EXAMPLE_PATH), href=EXAMPLE_URL, target="_blank", rel="noopener noreferrer"),
                    " trae un ejemplo completo con las plataformas disponibles (",
                    html.Code("chollometro"),
                    ", ",
                    html.Code("amazon"),
                    " por su ASIN, ",
                    html.Code("shopmania"),
                    ").",
                ],
                className="mb-2",
            ),
            html.Pre(EXAMPLE, className="small pw-example mb-0"),
        ],
        color="info",
    )


def _pager(page: int, total_pages: int, showing: int, total: int) -> html.Div:
    """The shared Anterior / Siguiente bar: ``Mostrando N de M · Página X de Y``.

    The bar is always built — the callback listens to both its buttons, and Dash never runs a callback whose Input
    is not in the page; the container hides it while everything fits on one page (``_pager_container`` when the tab
    is drawn, the callback's ``hidden`` output after a search, T-254).
    """
    return pagination_controls("price-watch", page, total_pages, showing, total, id_prefix="price-watch")


def _pager_container(bar: Any, total_pages: int) -> html.Div:
    """The bar in its place, hidden while one page holds everything."""
    return html.Div(bar, id=PAGER_ID, hidden=total_pages <= 1)


def page_view(products: list[dict[str, Any]], search: str, page: int, current_page: int | None, triggered: Any) -> tuple[Any, Any, int, bool]:
    """What the tab shows after a trigger: the cards of one page, its pager bar, the page number and whether the bar is hidden.

    Args:
        products: Every product of the snapshot.
        search: What the search box holds.
        page: The page asked for (1 when a trigger gave none).
        current_page: The page shown before the trigger.
        triggered: The id that fired: the search box (and its clear button) start over, the buttons move one page.
    """
    matched = filter_content(search, products, SEARCH_FIELDS) if search else products
    if triggered in (SEARCH_ID, f"{SEARCH_ID}-clear"):
        page = 1
    else:
        page = int(current_page or page or 1) + (1 if triggered == NEXT_ID else -1 if triggered == PREV_ID else 0)
    page_items, total_pages, page = paginate(matched, page, PER_PAGE)
    if not matched:
        return dbc.Alert(NO_DATA, color="info"), _pager(page, total_pages, 0, 0), page, True
    return html.Div([product_card(product, search) for product in page_items]), _pager(page, total_pages, len(page_items), len(matched)), page, total_pages <= 1


def render_price_watch_tab() -> dbc.Container:
    """Return the view as the tab is opened; called every time the tab is selected."""
    shell: list[Any] = [*_heading(), create_search_input(SEARCH_ID, "Buscar en Precios…", debounce=SEARCH_DEBOUNCE_MS)]
    if not has_products_list():
        return dbc.Container([*shell, html.Div(_empty_state(), id=RESULTS_ID), _pager_container(_pager(1, 1, 0, 0), 1), dcc.Store(id=PAGE_ID, data=1)], fluid=True)

    snapshot = load_snapshot()
    products = products_from(snapshot)
    page_items, total_pages, page = paginate(products, 1, PER_PAGE)
    if products:
        results: Any = html.Div([product_card(product) for product in page_items])
        under: Any = under_card(products)
    else:
        results = dbc.Alert(NOT_READ_YET if snapshot is None else NO_DATA, color="info")
        under = html.P(NOTHING_UNDER, id=UNDER_ID, className="text-muted small mb-3")
    return dbc.Container(
        [
            *shell,
            under,
            html.Div(results, id=RESULTS_ID),
            _pager_container(_pager(page, total_pages, len(page_items), len(products)), total_pages),
            dcc.Store(id=PAGE_ID, data=1),
            html.P(footer_text(snapshot, products), className="text-muted small mt-2"),
        ],
        fluid=True,
    )


# --- Callbacks for Interactivity ---


def register_price_watch_callbacks(app: Dash) -> None:
    """Register the Precios tab's callbacks: one per output component."""

    @app.callback(
        Output(RESULTS_ID, "children"),
        Output(PAGER_ID, "children"),
        Output(PAGE_ID, "data"),
        Output(PAGER_ID, "hidden"),  # a search that fits on one page hides the bar again (T-254)
        Input(SEARCH_ID, "value"),
        Input(PREV_ID, "n_clicks"),
        Input(NEXT_ID, "n_clicks"),
        State(PAGE_ID, "data"),
        prevent_initial_call=True,
    )
    def update_results(search: str | None, _prev: int | None, _next: int | None, current_page: int | None) -> Any:
        """Redraw the page for the search box or a pager button; a new search starts from the first page."""
        if is_public_request():  # T-251: the tab is not on the public page, and its callbacks answer nothing there
            raise PreventUpdate
        try:
            if not has_products_list():  # the empty state tells where the list goes: a search must not wipe it
                return dash.no_update, dash.no_update, dash.no_update, dash.no_update
            products = products_from(load_snapshot())
            return page_view(products, (search or "").strip(), 1, current_page, dash.ctx.triggered_id)
        except Exception as exc:  # show the failure in the tab instead of breaking the app
            logger.error(f"Precios: could not update the list: {error_text(exc)}\n{error_frames(exc)}")
            return dbc.Alert(f"No se pudo actualizar la lista: {error_text(exc)}", color="danger"), dash.no_update, dash.no_update, dash.no_update

    @app.callback(
        Output(SEARCH_ID, "value", allow_duplicate=True),
        Input(f"{SEARCH_ID}-clear", "n_clicks"),
        prevent_initial_call=True,
    )
    def clear_search(n_clicks: int | None) -> Any:
        """The clear button empties the search box; that change arrives as a new term."""
        if is_public_request():
            raise PreventUpdate
        return "" if n_clicks else dash.no_update
