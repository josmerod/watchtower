"""The Games tab's three price trackers (T-139, T-140 and T-225): lazy subtabs with a minimum-discount filter.

``Nintendo eShop JP``, ``Tiendas de claves`` and ``Tarjetas regalo`` are shells until they are opened: nothing of their files is
read when the tab renders, and their controllers run for the request that opens a subtab or changes one of its
filters. The callbacks are called the way the browser calls them, POST /_dash-update-component through Flask's
test client, so ``dash.ctx`` is Dash's own. Every table shows the base price beside the sale price and a discount
the ETL computed from the two; the eShop JP one shows the euros next to the yen.

Each subtab opens at its own minimum discount, and the gift cards on Spain; the filters stay adjustable, and the
counts line of the gift cards says what the region filter hides. The key shops merge one file per source: the
file a source writes only with a key the user opts into is there or is not, and the table shows what it finds,
except a file that nothing renews any more, which is left out with a line that says so.

The records are the ones the ETLs build from the real pages saved under Tests/etl/fixtures, so the tab reads the
shape the ETLs write. Fixtures only: every file lives under tmp_path, never data/.
"""

import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import dash
import dash_bootstrap_components as dbc
import pandas as pd
import pytest

from src.etl.games import exchange_rates as rates
from src.etl.games import games_get_eshop_jp as eshop
from src.etl.games import games_get_fanatical as fanatical
from src.etl.games import games_get_gift_cards as gift_cards
from src.etl.games import games_get_isthereanydeal_api as itad
from src.etl.games import games_get_key_shops as key_shops
from src.etl.games import games_tracker_common as trackers
from src.web.dashboard.components import games_tab

FIXTURES = Path(__file__).parents[2] / "etl" / "fixtures"
NOW = "2026-11-28T06:00:00+00:00"
BAR = "games-sub-tabs"
EXISTING_TABS = ["subtab-deals", "subtab-giveaways", "subtab-bundles", "subtab-trending"]  # Metacritic left with T-196: its feed answers 410 Gone
TRACKER_TABS = {"eshop_jp": "subtab-eshop-jp", "key_shops": "subtab-key-shops", "gift_cards": "subtab-gift-cards"}
DEFAULT_DISCOUNTS = {"eshop_jp": 50, "key_shops": 70, "gift_cards": 10}  # where each minimum-discount filter starts
OVERCOOKED = "Overcooked!® - オーバークック 王国のフルコース"
BOMBERMAN = "スーパーボンバーマン コレクション Nintendo Switch 2 Edition"
SYBERIA_URL = "https://www.instant-gaming.com/es/1245-comprar-syberia-2-pc-mac-juego-steam/"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# --- The records, as the three ETLs build them from the saved pages ---
def _rate():
    """The ECB rate of 2026-11-27, as the eShop JP ETL reads it from the saved answer."""
    return rates.parse_rate(json.loads(_fixture("frankfurter_ecb_jpy_eur.json")), NOW)


def _eshop_records(euros: bool = True) -> list[dict]:
    tiles = eshop.parse_listing_page(_fixture("eshop_jp_sale_listing.html"))
    prices = eshop.parse_prices(json.loads(_fixture("eshop_jp_price_api.json")))
    records = trackers.stamp_records(eshop.build_records(tiles, prices), "nsuid", [], NOW)
    return eshop.add_euros(records, _rate() if euros else None)


def _key_shop_records() -> list[dict]:
    pages = {
        "instant_gaming_daily_deal_product.html": "comprar-syberia-2",
        "instant_gaming_daily_deal_product_little_nightmares.html": "comprar-little-nightmares-iii",
        "instant_gaming_daily_deal_product_fc_points.html": "comprar-ea-sports-fc-24",
    }
    records = []
    for tile in trackers.parse_ig_tiles(_fixture("instant_gaming_daily_deals.html")):
        page = next(name for name, marker in pages.items() if marker in tile["url"])
        record = key_shops.build_record(tile, trackers.parse_ig_product(_fixture(page)))
        assert record is not None
        records.append(record)
    return trackers.stamp_records(records, "deal_id", [], NOW)


def _fanatical_records() -> list[dict]:
    """The deals the Fanatical ETL builds from its saved answer (written by hand from the API's Swagger: no key exists)."""
    return trackers.stamp_records(fanatical.build_records(json.loads(_fixture("fanatical_products.json"))), "deal_id", [], NOW)


def _itad_records() -> list[dict]:
    """The deals the IsThereAnyDeal ETL builds from its saved answer (written by hand from the API's documented example)."""
    return trackers.stamp_records(itad.build_records(json.loads(_fixture("isthereanydeal_deals.json"))["list"]), "deal_id", [], NOW)


def _gift_card_records() -> list[dict]:
    records = []
    for page in ("eneba_gift_cards_page.html", "eneba_gift_cards_last_page.html"):
        page_cards, _next = gift_cards.parse_eneba_page(_fixture(page))
        records.extend(page_cards)
    for tile in trackers.parse_ig_tiles(_fixture("instant_gaming_gift_cards_shelf.html")):
        face_value = gift_cards.face_value_eur(tile["title"])
        if face_value is None or tile.get("price") is None:
            continue
        product = trackers.parse_ig_product(_fixture("instant_gaming_card_product_15.html" if "-15eur-" in tile["url"] else "instant_gaming_card_product.html"))
        card = gift_cards.build_ig_card(tile, product, face_value, "Nintendo eShop")
        assert card is not None
        records.append(card)
    return trackers.stamp_records(records, "card_id", [], NOW)


RECORDS = {"eshop_jp": _eshop_records, "key_shops": _key_shop_records, "gift_cards": _gift_card_records}


# --- Component trees, before and after serialization ---
def _walk(node):
    """Yield every node of a Dash component tree, strings included."""
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    for child in children if isinstance(children, (list, tuple)) else [children]:
        yield from _walk(child)


def _by_id(root, component_id: str) -> list:
    return [node for node in _walk(root) if getattr(node, "id", None) == component_id]


def _ids(root) -> set[str]:
    return {node.id for node in _walk(root) if isinstance(getattr(node, "id", None), str)}


def _shown(node) -> list[str]:
    """Every string a component tree shows, in document order, from the tree or from its JSON."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return _shown(node.get("props", {}).get("children"))
    if isinstance(node, (list, tuple)):
        return [text for child in node for text in _shown(child)]
    if node is None or not hasattr(node, "children"):
        return []
    return _shown(node.children)


def _of_type(node, kind: str) -> list[dict]:
    """Every serialized component of one Dash type below ``node``."""
    if isinstance(node, dict):
        return ([node] if node.get("type") == kind else []) + _of_type(node.get("props", {}).get("children"), kind)
    if isinstance(node, list):
        return [found for child in node for found in _of_type(child, kind)]
    return []


def _rows(table: dict) -> list[list[list[str]]]:
    """The body of a serialized table, row by row, each row as the texts of its cells."""
    body = _of_type(table, "Tbody")[0]
    return [_shown(row["props"]["children"]) for row in body["props"]["children"]]


def _links(node) -> list[str]:
    return [link["props"].get("href") for link in _of_type(node, "A")]


def _ident(key: str) -> str:
    return f"games-{key.replace('_', '-')}"


def _pin_the_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The subtabs believe it is NOW, the moment the files were written."""
    monkeypatch.setattr(games_tab, "_utc_now", lambda: pd.Timestamp(NOW))


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    """The three tracker files under tmp_path, built from the saved pages; every other source finds no file.

    A key shop source that needs a key (Fanatical, IsThereAnyDeal) has no file either, as on a machine without it.
    The subtabs read the clock as NOW, the moment the files were written: no test depends on the day it runs.
    """
    _pin_the_clock(monkeypatch)
    monkeypatch.setattr(games_tab, "get_data_path", lambda domain, name: str(tmp_path / name))
    for key, tracker in games_tab.GAME_TRACKERS.items():
        file_name = tracker["file"]
        (tmp_path / file_name).write_text(json.dumps(RECORDS[key](), ensure_ascii=False), encoding="utf-8")
        monkeypatch.setitem(tracker, "repos", {name: games_tab.GamesRepository(str(tmp_path / name)) for name in tracker["repos"]})
    for name in ("deals_repo", "giveaways_repo", "trending_repo"):
        monkeypatch.setattr(games_tab, name, games_tab.GamesRepository(str(tmp_path / f"{name}.json")))
    return tmp_path


def _only_tracker_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """Point every tracker repository at tmp_path, where only the files ``names`` say are; the clock reads NOW."""
    _pin_the_clock(monkeypatch)
    monkeypatch.setattr(games_tab, "get_data_path", lambda domain, name: str(tmp_path / name))
    for tracker in games_tab.GAME_TRACKERS.values():
        monkeypatch.setitem(tracker, "repos", {name: games_tab.GamesRepository(str(tmp_path / name)) for name in tracker["repos"]})
    for name in ("deals_repo", "giveaways_repo", "trending_repo"):
        monkeypatch.setattr(games_tab, name, games_tab.GamesRepository(str(tmp_path / f"{name}.json")))
    for name, records in (("key_shop_deals.json", RECORDS["key_shops"]), ("fanatical_deals.json", _fanatical_records)):
        if name in names:
            (tmp_path / name).write_text(json.dumps(records(), ensure_ascii=False), encoding="utf-8")


def _app(layout=None) -> dash.Dash:
    app = dash.Dash("test-games-trackers", external_stylesheets=[dbc.themes.BOOTSTRAP])
    app.layout = layout if layout is not None else games_tab.render_games_tab()
    games_tab.register_games_callbacks(app)
    return app


# --- Calling a controller as the browser does ---
def _controller(app: dash.Dash, key: str) -> dict:
    """The callback that fills a tracker subtab, as the app lists it for the renderer."""
    return next(cb for cb in app._callback_list if f"{_ident(key)}-content.children" in cb["output"])


def _layout_values(app: dash.Dash) -> dict[str, Any]:
    """What the layout gives each filter: what a reload starts from, and what the browser sends along with a change."""
    return {node.id: node.value for node in _walk(app.layout) if isinstance(getattr(node, "id", None), str) and hasattr(node, "value")}


def _call(app: dash.Dash, key: str, values: dict[str, Any], changed=(), rendered: bool = False) -> dict:
    """POST to the controller of ``key`` with its inputs; ``values`` holds what each input holds, by id.

    An input ``values`` does not name holds what the layout gives it, as it does in a browser that was just loaded.
    """
    cb = _controller(app, key)
    defaults = _layout_values(app)
    state_value = {"-rendered": rendered}

    def slot(spec: dict) -> dict:
        suffix = next((ending for ending in state_value if spec["id"].endswith(ending)), None)
        value = values[spec["id"]] if spec["id"] in values else defaults.get(spec["id"], state_value[suffix] if suffix else None)
        return {"id": spec["id"], "property": spec["property"], "value": value}

    outputs = [dict(zip(("id", "property"), part.rsplit(".", 1), strict=True)) for part in cb["output"][2:-2].split("...")]
    body = {"output": cb["output"], "outputs": outputs, "inputs": [slot(spec) for spec in cb["inputs"]], "changedPropIds": list(changed), "state": [slot(spec) for spec in cb["state"]]}
    response = app.server.test_client().post("/_dash-update-component", json=body)
    assert response.status_code in (200, 204), response.get_data(as_text=True)[-800:]  # 204: every output was no_update
    return {} if response.status_code == 204 else response.get_json()["response"]


def _any_discount(key: str) -> dict[str, int]:
    """The minimum-discount filter of ``key`` set to "Any discount"."""
    return {f"{_ident(key)}-min-discount": 0}


def _every_region(key: str) -> dict[str, str]:
    """The region filter of ``key`` set to "Todas las regiones"; nothing for a subtab without one."""
    return {f"{_ident(key)}-region": "all"} if "regions" in games_tab.GAME_TRACKERS[key] else {}


def _open(app: dash.Dash, key: str, **values: Any) -> dict:
    """The browser telling the bar that the subtab of ``key`` is now the one in view; ``values`` override filters."""
    return _call(app, key, {BAR: TRACKER_TABS[key], **values}, [f"{BAR}.active_tab"])


# --- The layout ---
def test_the_bar_opens_on_deals_and_ends_with_three_shells(root, monkeypatch) -> None:
    for tracker in games_tab.GAME_TRACKERS.values():
        for repo in tracker["repos"].values():
            monkeypatch.setattr(repo, "get", lambda **_kw: pytest.fail("a tracker file was read while the tab rendered"))

    layout = games_tab.render_games_tab()

    bar = _by_id(layout, BAR)[0]
    assert bar.active_tab == "subtab-deals"  # set in the layout: unset, the bar sets it on mount and that fires the controllers
    assert [tab.tab_id for tab in bar.children] == EXISTING_TABS + list(TRACKER_TABS.values())
    assert [tab.label for tab in bar.children][len(EXISTING_TABS) :] == ["Nintendo eShop JP", "Tiendas de claves", "Tarjetas regalo"]
    for key in TRACKER_TABS:
        assert _shown(_by_id(layout, f"{_ident(key)}-content")[0]) == ["Cargando…"]  # its controller has not run yet
        discount_filter = _by_id(layout, f"{_ident(key)}-min-discount")[0]
        assert [option["value"] for option in discount_filter.options] == [0, 10, 25, 50, 70, 75, 90]
        assert [option["label"] for option in discount_filter.options] == ["Cualquier descuento"] + [f"{percent} % de descuento o más" for percent in (10, 25, 50, 70, 75, 90)]
        assert _by_id(layout, f"{_ident(key)}-platform")[0].placeholder == "Todas las plataformas"
        assert discount_filter.value == DEFAULT_DISCOUNTS[key]  # where the filter starts
        assert discount_filter.value in [option["value"] for option in discount_filter.options]  # a value outside the options would show nothing
        region_filter = _by_id(layout, f"{_ident(key)}-region")
        assert len(region_filter) == (1 if key == "gift_cards" else 0)  # only the gift cards are filtered by region
        if region_filter:
            assert [(option["label"], option["value"]) for option in region_filter[0].options] == [("España", "spain"), ("Europa", "europe"), ("Todas las regiones", "all")]
            assert region_filter[0].value == "spain"  # where the filter starts


def test_every_id_each_controller_uses_is_in_the_layout(root) -> None:
    """The renderer skips a callback while one of its ids is missing, and with suppress_callback_exceptions nothing says so."""
    app = _app()
    layout_ids = _ids(app.layout)
    controllers = [_controller(app, key) for key in TRACKER_TABS]
    outputs = [part for cb in controllers for part in cb["output"][2:-2].split("...")]

    assert len(set(outputs)) == len(outputs) == 9  # one writer per Output id: the Single Callback Pattern
    for key in TRACKER_TABS:
        cb = _controller(app, key)
        ident = _ident(key)
        assert cb["prevent_initial_call"] is True
        filters = [f"{ident}-min-discount", f"{ident}-platform"] + [f"{ident}-region"] * (key == "gift_cards")
        assert [spec["id"] for spec in cb["inputs"]] == [BAR] + filters  # the inputs come in the order the controller takes them
        assert [spec["id"] for spec in cb["state"]] == [f"{ident}-rendered"]
        assert [part.rsplit(".", 1)[0] for part in cb["output"][2:-2].split("...")] == [f"{ident}-content", f"{ident}-platform", f"{ident}-rendered"]
        for spec in cb["inputs"] + cb["state"]:
            assert spec["id"] in layout_ids
        for part in cb["output"][2:-2].split("..."):
            assert part.rsplit(".", 1)[0] in layout_ids


def test_with_only_a_tracker_file_the_tab_shows_its_subtabs(tmp_path, monkeypatch) -> None:
    _only_tracker_file(tmp_path, monkeypatch, "key_shop_deals.json")

    layout = games_tab.render_games_tab()

    texts = _shown(layout)
    assert "games-sub-tabs" in _ids(layout)
    assert "Faltan todos los archivos" not in texts and "No se pudieron cargar los datos de juegos" not in texts
    assert "Sin datos de ofertas todavía o no se pudieron cargar." in texts  # the eager subtabs say what they could not load


def test_with_only_the_file_of_a_keyed_source_the_tab_shows_its_subtabs_too(tmp_path, monkeypatch) -> None:
    """A source without its key writes no file: the file of another one is enough for the subtabs to be there."""
    _only_tracker_file(tmp_path, monkeypatch, "fanatical_deals.json")

    layout = games_tab.render_games_tab()

    assert "games-sub-tabs" in _ids(layout)
    assert "Faltan todos los archivos" not in _shown(layout)


# --- Opening a tracker subtab ---
def test_opening_the_eshop_subtab_shows_the_euros_next_to_the_yen(root) -> None:
    response = _open(_app(), "eshop_jp", **_any_discount("eshop_jp"))

    content = response[f"{_ident('eshop_jp')}-content"]["children"]
    assert _shown(content[0]) == ["3 títulos en oferta · los mayores descuentos primero"]
    table = _of_type(content[1], "Table")[0]
    assert _shown(table["props"]["children"][0]) == ["Título", "Plataforma", "Precio base", "Precio de oferta", "Descuento", "Termina"]
    # At the ECB rate of 2026-11-27 (0.0057205 euro a yen): 4,100 yen is 23.45 euro, 1,230 is 7.04
    assert _rows(table) == [
        [OVERCOOKED, "Nintendo Switch", "23,45 € (4.100 ¥)", "7,04 € (1.230 ¥)", "70%", "2026-12-02"],
        ["モンスターハンターワイルズ", "Nintendo Switch 2", "28,55 € (4.990 ¥)", "21,41 € (3.742 ¥)", "25%", "2027-01-07"],
        [BOMBERMAN, "Nintendo Switch 2 Edition", "18,88 € (3.300 ¥)", "15,10 € (2.640 ¥)", "20%", "2026-12-06"],
    ]
    assert _links(table) == [
        "https://store-jp.nintendo.com/item/software/D70010000038868",
        "https://store-jp.nintendo.com/item/software/D70010000102604",
        "https://store-jp.nintendo.com/item/software/D70010000113450",
    ]
    # The note states the rate and its day, as every record carries them
    assert _shown(content[2]) == [
        "Precios en yenes (¥) tal como los lista la tienda japonesa, y en euros al tipo de referencia del BCE del 2026-11-27 (1 € = 174,81 ¥, Frankfurter). Una oferta termina a medianoche en Japón."
    ]
    assert {option["value"] for option in response[f"{_ident('eshop_jp')}-platform"]["options"]} == {"Nintendo Switch", "Nintendo Switch 2", "Nintendo Switch 2 Edition"}
    assert response[f"{_ident('eshop_jp')}-rendered"]["data"] is True


def test_eshop_records_without_euros_show_the_yen_alone(root) -> None:
    """A file written before a rate was ever read, or while the rate API was down with none kept."""
    (root / "eshop_jp_deals.json").write_text(json.dumps(_eshop_records(euros=False), ensure_ascii=False), encoding="utf-8")

    content = _open(_app(), "eshop_jp")[f"{_ident('eshop_jp')}-content"]["children"]

    table = _of_type(content[1], "Table")[0]
    assert _rows(table)[0] == [OVERCOOKED, "Nintendo Switch", "¥4,100", "¥1,230", "70%", "2026-12-02"]
    assert _shown(content[2]) == ["Precios en yenes (¥) tal como los lista la tienda japonesa. Una oferta termina a medianoche en Japón."]


def test_the_yen_note_names_the_publisher_of_the_rate_or_leaves_it_out() -> None:
    """The ETL names the ECB; a file naming another publisher, or nobody, still reads as one sentence."""
    def note(source: object) -> str:
        return games_tab._eshop_note(pd.DataFrame({"fx_rate": [0.0057205], "fx_rate_date": ["2026-11-27"], "fx_rate_source": [source]}))

    assert note("ecb") == "Precios en yenes (¥) tal como los lista la tienda japonesa, y en euros al tipo de referencia del BCE del 2026-11-27 (1 € = 174,81 ¥, Frankfurter). Una oferta termina a medianoche en Japón."
    assert note("fed") == "Precios en yenes (¥) tal como los lista la tienda japonesa, y en euros al tipo de referencia del Fed del 2026-11-27 (1 € = 174,81 ¥, Frankfurter). Una oferta termina a medianoche en Japón."
    assert note(None) == "Precios en yenes (¥) tal como los lista la tienda japonesa, y en euros al tipo de referencia del 2026-11-27 (1 € = 174,81 ¥, Frankfurter). Una oferta termina a medianoche en Japón."


def test_the_sale_price_is_bold_and_the_base_price_is_beside_it(root) -> None:
    table = _of_type(_open(_app(), "key_shops", **_any_discount("key_shops"))[f"{_ident('key_shops')}-content"]["children"][1], "Table")[0]

    assert _shown(table["props"]["children"][0]) == ["Título", "Tienda", "Plataforma", "Canjear en", "Región", "Precio base", "Precio de oferta", "Descuento", "Termina"]
    first = _of_type(table, "Tbody")[0]["props"]["children"][0]["props"]["children"]
    assert [(cell["type"], _shown(cell), cell["props"].get("className")) for cell in first[5:7]] == [("Td", ["€13.00"], "text-nowrap"), ("Td", ["€0.99"], "fw-bold text-nowrap")]
    # Only the title wraps: a date or a price broke over two lines ("2026-11-" over "28") and every row was two lines tall
    assert [cell["props"].get("className") for cell in first] == [None, "text-nowrap", "text-nowrap", "text-nowrap", "text-nowrap", "text-nowrap", "fw-bold text-nowrap", "text-nowrap", "text-nowrap"]
    assert {cell["props"]["className"] for cell in _of_type(table, "Th")} == {"text-nowrap"}
    assert _rows(table) == [
        ["Syberia 2", "Instant Gaming", "PC & Mac", "Steam", "N/A", "€13.00", "€0.99", "92%", "2026-11-28"],  # 13 -> 0.99
        ["EA Sports FC 24 - 12000 FC Points", "Instant Gaming", "PC", "EA App", "N/A", "€100.00", "€15.99", "84%", "2026-11-28"],
        ["Little Nightmares III Deluxe Edition", "Instant Gaming", "PC", "Steam", "Europa", "€60.00", "€24.99", "58%", "2026-11-28"],
    ]
    assert _links(table)[0] == SYBERIA_URL


def test_the_gift_card_table_shows_the_face_value_beside_the_price(root) -> None:
    content = _open(_app(), "gift_cards", **_any_discount("gift_cards"), **_every_region("gift_cards"))[f"{_ident('gift_cards')}-content"]["children"]
    table = _of_type(content[1], "Table")[0]

    assert _shown(content[0]) == ["8 tarjetas regalo por debajo de su valor facial · los mayores descuentos primero"]
    assert _shown(table["props"]["children"][0]) == ["Tarjeta", "Tienda", "Plataforma", "Región", "Valor facial", "Precio", "Descuento"]
    rows = _rows(table)
    assert rows[0] == ["Tarjeta Playstation Network 80 EUR (ES) PSN Key SPAIN", "Eneba", "PlayStation Store", "España", "€80.00", "€67.97", "15%"]
    assert ["Tarjeta Nintendo eShop 50€", "Instant Gaming", "Nintendo eShop", "Europa", "€50.00", "€45.39", "9%"] in rows
    assert [row[-1] for row in rows] == ["15%", "15%", "15%", "13%", "10%", "9%", "7%", "5%"]  # the best discount first; 45.39 out of 50 is 9%, 13.89 out of 15 is 7%
    assert _links(table)[0] == "https://www.eneba.com/es/psn-playstation-network-card-80-eur-es-psn-key-spain"


def test_another_subtab_leaves_the_trackers_alone(root) -> None:
    app = _app()

    assert _call(app, "eshop_jp", {BAR: "subtab-deals"}, [f"{BAR}.active_tab"]) == {}  # back on Deals
    assert _call(app, "key_shops", {BAR: "subtab-deals"}) == {}  # a call without a change (a tab left open across a deploy)
    assert _call(app, "gift_cards", {BAR: "subtab-eshop-jp"}, [f"{BAR}.active_tab"]) == {}  # the subtab next door


def test_a_hundred_rows_fit_and_the_line_says_so(root) -> None:
    tiled = [dict(record, nsuid=f"{record['nsuid']}{n:02d}", title=f"{record['title']} #{n}") for n in range(40) for record in _eshop_records()]
    (root / "eshop_jp_deals.json").write_text(json.dumps(tiled, ensure_ascii=False), encoding="utf-8")

    content = _open(_app(), "eshop_jp", **_any_discount("eshop_jp"))[f"{_ident('eshop_jp')}-content"]["children"]

    assert _shown(content[0]) == ["120 títulos en oferta · los mayores descuentos primero, se muestran 100"]
    assert len(_rows(_of_type(content[1], "Table")[0])) == 100


# --- The filters ---
@pytest.mark.parametrize(
    ("key", "line", "shown"),
    [
        ("eshop_jp", "1 de 3 títulos en oferta · con 50 % de descuento o más · los mayores descuentos primero", ["70%"]),  # only Overcooked! is at 50% or more
        ("key_shops", "2 de 3 ofertas · con 70 % de descuento o más · los mayores descuentos primero", ["92%", "84%"]),
        ("gift_cards", "4 de 8 tarjetas regalo por debajo de su valor facial · con 10 % de descuento o más · 3 de Europa ocultas · los mayores descuentos primero", ["15%", "15%", "15%", "13%"]),  # the cards of Spain at 10% or more
    ],
)
def test_each_subtab_opens_at_its_own_minimum_discount(root, key, line, shown) -> None:
    ident = _ident(key)

    response = _open(_app(), key)  # the filters hold what the layout gives them

    content = response[f"{ident}-content"]["children"]
    assert _shown(content[0]) == [line]
    table = _of_type(content[1], "Table")[0]
    column = _shown(table["props"]["children"][0]).index("Descuento")
    assert [row[column] for row in _rows(table)] == shown  # the best discount first, down to the default
    assert f"{ident}-min-discount" not in response  # the controller never writes a filter: the default is not pushed back


def test_the_filter_can_be_lowered_to_any_discount_and_a_reload_starts_over(root) -> None:
    """The default is where the filter starts, not a floor: it stays where the user puts it, and a reload starts again at it."""
    app = _app()
    for key, count in (("eshop_jp", "3 títulos en oferta"), ("key_shops", "3 ofertas"), ("gift_cards", "8 tarjetas regalo por debajo de su valor facial")):
        ident = _ident(key)

        response = _call(app, key, {BAR: TRACKER_TABS[key], **_any_discount(key), **_every_region(key)}, [f"{ident}-min-discount.value"], rendered=True)

        content = response[f"{ident}-content"]["children"]
        assert _shown(content[0]) == [f"{count} · los mayores descuentos primero"]  # no "con N % de descuento o más": the user asked for every row
        assert f"{ident}-min-discount" not in response
        assert _by_id(games_tab.render_games_tab(), f"{ident}-min-discount")[0].value == DEFAULT_DISCOUNTS[key]  # the layout is built again on reload
    assert {key: tracker["default_discount"] for key, tracker in games_tab.GAME_TRACKERS.items()} == DEFAULT_DISCOUNTS  # and no callback moved a default


def test_the_minimum_discount_filter_narrows_the_table(root) -> None:
    response = _call(_app(), "key_shops", {BAR: "subtab-key-shops", f"{_ident('key_shops')}-min-discount": 90}, [f"{_ident('key_shops')}-min-discount.value"], rendered=True)
    content = response[f"{_ident('key_shops')}-content"]["children"]

    assert _shown(content[0]) == ["1 de 3 ofertas · con 90 % de descuento o más · los mayores descuentos primero"]
    assert _rows(_of_type(content[1], "Table")[0]) == [["Syberia 2", "Instant Gaming", "PC & Mac", "Steam", "N/A", "€13.00", "€0.99", "92%", "2026-11-28"]]


def test_the_platform_filter_narrows_the_table(root) -> None:
    response = _call(_app(), "eshop_jp", {BAR: "subtab-eshop-jp", f"{_ident('eshop_jp')}-platform": "Nintendo Switch 2", **_any_discount("eshop_jp")}, [f"{_ident('eshop_jp')}-platform.value"], rendered=True)
    content = response[f"{_ident('eshop_jp')}-content"]["children"]

    assert _shown(content[0]) == ["1 de 3 títulos en oferta · en Nintendo Switch 2 · los mayores descuentos primero"]
    assert _rows(_of_type(content[1], "Table")[0]) == [["モンスターハンターワイルズ", "Nintendo Switch 2", "28,55 € (4.990 ¥)", "21,41 € (3.742 ¥)", "25%", "2027-01-07"]]


def test_both_filters_together_and_nothing_left(root) -> None:
    ident = _ident("gift_cards")
    response = _call(_app(), "gift_cards", {BAR: "subtab-gift-cards", f"{ident}-platform": "Nintendo eShop", f"{ident}-min-discount": 10, **_every_region("gift_cards")}, [f"{ident}-min-discount.value"], rendered=True)
    content = response[f"{ident}-content"]["children"]

    assert _shown(content[0]) == ["2 de 8 tarjetas regalo por debajo de su valor facial · con 10 % de descuento o más · en Nintendo eShop · los mayores descuentos primero"]
    assert _rows(_of_type(content[1], "Table")[0]) == [
        ["Tarjeta Nintendo eShop 100 EUR Key SPAIN", "Eneba", "Nintendo eShop", "España", "€100.00", "€84.99", "15%"],
        ["Tarjeta Nintendo eShop 15 EUR Key EUROPE", "Eneba", "Nintendo eShop", "Europa", "€15.00", "€13.49", "10%"],
    ]

    response = _call(_app(), "gift_cards", {BAR: "subtab-gift-cards", f"{ident}-platform": "Xbox Live", **_every_region("gift_cards")}, [f"{ident}-platform.value"], rendered=True)
    content = response[f"{ident}-content"]["children"]
    assert _shown(content[0]) == ["0 de 8 tarjetas regalo por debajo de su valor facial · con 10 % de descuento o más · en Xbox Live · los mayores descuentos primero"]  # the discount it starts at
    assert _shown(content[1]) == ["Ninguna fila coincide con estos filtros."]  # the alert, not a table
    assert _of_type(content[1], "Table") == []


# --- The region filter of the gift cards: España unless the user picks otherwise ---
def _gift_card_rows(content: list) -> tuple[list[str], list[list[list[str]]]]:
    table = _of_type(content[1], "Table")[0]
    return _shown(content[0]), _rows(table)


def test_the_gift_cards_open_on_spain_and_the_line_says_what_is_hidden(root) -> None:
    ident = _ident("gift_cards")

    response = _open(_app(), "gift_cards")

    line, rows = _gift_card_rows(response[f"{ident}-content"]["children"])
    assert line == ["4 de 8 tarjetas regalo por debajo de su valor facial · con 10 % de descuento o más · 3 de Europa ocultas · los mayores descuentos primero"]
    assert {row[3] for row in rows} == {"España"}  # the Region column: no card of Europe on screen
    assert f"{ident}-region" not in response  # the controller never writes a filter: the default is not pushed back


def test_europe_stays_one_pick_away_and_says_what_it_hides(root) -> None:
    app = _app()
    ident = _ident("gift_cards")
    region = f"{ident}-region"

    response = _call(app, "gift_cards", {BAR: "subtab-gift-cards", region: "europe", **_any_discount("gift_cards")}, [f"{region}.value"], rendered=True)
    line, rows = _gift_card_rows(response[f"{ident}-content"]["children"])
    assert line == ["3 de 8 tarjetas regalo por debajo de su valor facial · 5 de España ocultas · los mayores descuentos primero"]
    assert {row[3] for row in rows} == {"Europa"}

    response = _call(app, "gift_cards", {BAR: "subtab-gift-cards", region: "all", **_any_discount("gift_cards")}, [f"{region}.value"], rendered=True)
    line, rows = _gift_card_rows(response[f"{ident}-content"]["children"])
    assert line == ["8 tarjetas regalo por debajo de su valor facial · los mayores descuentos primero"]  # every region: nothing hidden, nothing said
    assert {row[3] for row in rows} == {"España", "Europa"}


def test_one_hidden_card_and_a_card_of_another_region_are_counted_alike(root) -> None:
    """A single hidden card reads "oculta", and a card that is neither España nor Europa is not passed over in silence."""
    records = _gift_card_records()
    europe = next(record for record in records if record["region_scope"] == "europe")
    other = dict(records[0], card_id="eneba:global", title="Tarjeta Playstation Network 50 EUR Key GLOBAL", region="Global", region_scope="global", discount_pct=20)
    (root / "gift_card_deals.json").write_text(json.dumps([europe, other] + [record for record in records if record["region_scope"] == "spain"], ensure_ascii=False), encoding="utf-8")
    ident = _ident("gift_cards")

    line, rows = _gift_card_rows(_open(_app(), "gift_cards")[f"{ident}-content"]["children"])

    assert line == ["4 de 7 tarjetas regalo por debajo de su valor facial · con 10 % de descuento o más · 1 de Europa oculta y 1 de otras regiones oculta · los mayores descuentos primero"]
    assert {row[3] for row in rows} == {"España"}  # the global card, at 20% off, is hidden as well and counted


# --- Requests a controller does not answer with a table ---
def test_back_on_a_subtab_whose_table_is_on_screen_costs_no_render(root) -> None:
    app = _app()

    assert _open(app, "gift_cards") != {}
    assert _call(app, "gift_cards", {BAR: "subtab-gift-cards"}, [f"{BAR}.active_tab"], rendered=True) == {}  # the table of the first visit is still there


def test_a_file_that_cannot_be_read_says_so(root) -> None:
    (root / "gift_card_deals.json").write_text("{not json", encoding="utf-8")
    ident = _ident("gift_cards")

    response = _open(_app(), "gift_cards")

    assert _shown(response[f"{ident}-content"]["children"]) == ["No se pudieron cargar los datos de tarjetas regalo, o no hay datos todavía."]
    assert response[f"{ident}-rendered"]["data"] is False  # the next visit asks again: the file may have come
    assert f"{ident}-platform" not in response


# --- The key shops: one file per source, merged ---
KEY_SHOP_NOTE = [  # the note when only Instant Gaming is there, as on a machine without either key
    "En pantalla: Instant Gaming (la selección del día). ",
    "El descuento se calcula a partir del precio normal y el de oferta. ",
    "Instant Gaming no necesita clave; Fanatical e IsThereAnyDeal aparecen cuando se configuran sus claves.",
]


def test_the_deals_of_every_key_shop_source_share_one_table_sorted_by_discount(root) -> None:
    (root / "fanatical_deals.json").write_text(json.dumps(_fanatical_records(), ensure_ascii=False), encoding="utf-8")  # the user set FANATICAL_API_KEY

    response = _open(_app(), "key_shops", **_any_discount("key_shops"))
    content = response[f"{_ident('key_shops')}-content"]["children"]

    assert _shown(content[0]) == ["8 ofertas · los mayores descuentos primero"]
    table = _of_type(content[1], "Table")[0]
    assert _rows(table) == [  # both sources, the best discount first: a deal at 12% off comes after one at 58%
        ["Cosmic Voyager Bundle", "Fanatical", "PC & Mac", "Steam", "N/A", "€29.99", "€1.99", "93%", "2026-12-01"],
        ["Syberia 2", "Instant Gaming", "PC & Mac", "Steam", "N/A", "€13.00", "€0.99", "92%", "2026-11-28"],
        ["EA Sports FC 24 - 12000 FC Points", "Instant Gaming", "PC", "EA App", "N/A", "€100.00", "€15.99", "84%", "2026-11-28"],
        ["Train Sim World 4: Special Edition", "Fanatical", "PC", "Uplay", "N/A", "€9.99", "€2.49", "75%", "2026-12-05"],
        ["Puzzle Quest Collection", "Fanatical", "Nintendo Switch", "Switch", "N/A", "€49.99", "€14.99", "70%", "2026-12-04"],
        ["Open Roads", "Fanatical", "PC & Mac", "Drm_free", "N/A", "€59.99", "€23.99", "60%", "2026-12-08"],
        ["Little Nightmares III Deluxe Edition", "Instant Gaming", "PC", "Steam", "Europa", "€60.00", "€24.99", "58%", "2026-11-28"],
        ["Football Manager 2023", "Fanatical", "PC", "Steam", "N/A", "€44.99", "€39.59", "12%", "2026-12-08"],
    ]
    assert _shown(content[2]) == [
        "En pantalla: Instant Gaming (la selección del día), Fanatical (las ofertas en tendencia). ",
        KEY_SHOP_NOTE[1],
        KEY_SHOP_NOTE[2],
    ]
    assert {option["value"] for option in response[f"{_ident('key_shops')}-platform"]["options"]} == {"PC", "PC & Mac", "Nintendo Switch"}
    assert _links(table)[0] == "https://www.fanatical.com/en/bundle/cosmic-voyager-bundle?utm_medium=partner&utm_campaign=DynamicAdAPI"


def test_the_filters_of_the_key_shops_reach_every_source(root) -> None:
    (root / "fanatical_deals.json").write_text(json.dumps(_fanatical_records(), ensure_ascii=False), encoding="utf-8")
    ident = _ident("key_shops")

    response = _open(_app(), "key_shops")  # the default: 70% off or more
    content = response[f"{ident}-content"]["children"]
    assert _shown(content[0]) == ["5 de 8 ofertas · con 70 % de descuento o más · los mayores descuentos primero"]
    assert [row[1] for row in _rows(_of_type(content[1], "Table")[0])] == ["Fanatical", "Instant Gaming", "Instant Gaming", "Fanatical", "Fanatical"]

    response = _call(_app(), "key_shops", {BAR: "subtab-key-shops", f"{ident}-platform": "Nintendo Switch", **_any_discount("key_shops")}, [f"{ident}-platform.value"], rendered=True)
    content = response[f"{ident}-content"]["children"]
    assert _shown(content[0]) == ["1 de 8 ofertas · en Nintendo Switch · los mayores descuentos primero"]
    assert [row[:2] for row in _rows(_of_type(content[1], "Table")[0])] == [["Puzzle Quest Collection", "Fanatical"]]


def test_the_deals_is_there_anydeal_compares_join_the_table_and_it_gets_the_credit(root) -> None:
    """Its terms ask for a link back: the note gives one as soon as its prices are on screen."""
    (root / "fanatical_deals.json").write_text(json.dumps(_fanatical_records(), ensure_ascii=False), encoding="utf-8")
    (root / "isthereanydeal_deals.json").write_text(json.dumps(_itad_records(), ensure_ascii=False), encoding="utf-8")

    response = _open(_app(), "key_shops", **_any_discount("key_shops"))
    content = response[f"{_ident('key_shops')}-content"]["children"]

    assert _shown(content[0]) == ["13 ofertas · los mayores descuentos primero"]  # 3 of Instant Gaming, 5 of Fanatical, 5 of the stores IsThereAnyDeal compares
    assert [tuple(row[i] for i in (0, 1, 7, 8)) for row in _rows(_of_type(content[1], "Table")[0])] == [  # title, shop, discount, ends
        ("Cosmic Voyager Bundle", "Fanatical", "93%", "2026-12-01"),
        ("Syberia 2", "Instant Gaming", "92%", "2026-11-28"),
        ("Shadow of the Tomb Raider: Definitive Edition", "GOG", "90%", "N/A"),  # the API states no end for this one
        ("EA Sports FC 25", "GreenManGaming", "87%", "2026-12-01"),
        ("EA Sports FC 24 - 12000 FC Points", "Instant Gaming", "84%", "2026-11-28"),
        ("Celeste", "Steam", "80%", "2026-12-05"),
        ("Train Sim World 4: Special Edition", "Fanatical", "75%", "2026-12-05"),
        ("Puzzle Quest Collection", "Fanatical", "70%", "2026-12-04"),
        ("Open Roads", "Fanatical", "60%", "2026-12-08"),
        ("Little Nightmares III Deluxe Edition", "Instant Gaming", "58%", "2026-11-28"),
        ("Stardew Valley", "Humble Store", "42%", "2026-12-08"),
        ("Cyberpunk 2077: Phantom Liberty", "Epic Game Store", "33%", "2026-12-10"),
        ("Football Manager 2023", "Fanatical", "12%", "2026-12-08"),
    ]
    assert _shown(content[2]) == [
        "En pantalla: Instant Gaming (la selección del día), Fanatical (las ofertas en tendencia), las tiendas que compara IsThereAnyDeal. ",
        KEY_SHOP_NOTE[1],
        KEY_SHOP_NOTE[2],
        " Precios comparados por ",
        "IsThereAnyDeal",
        ".",
    ]
    assert _links(content[2]) == ["https://isthereanydeal.com"]
    assert {f"https://itad.link/018d9386-0000-7319-8ecc-0000000000b{n}/" for n in (1, 3, 4, 5, 6)} <= set(_links(content[1]))  # the links as the API gives them
    assert "historyLow" not in json.dumps(_itad_records()) and "flag" not in json.dumps(_itad_records())  # and no "historic low" of its own reaches the table


def test_itad_alone_still_shows_the_subtab_and_the_credit(tmp_path, monkeypatch) -> None:
    _only_tracker_file(tmp_path, monkeypatch)
    (tmp_path / "isthereanydeal_deals.json").write_text(json.dumps(_itad_records(), ensure_ascii=False), encoding="utf-8")
    ident = _ident("key_shops")

    assert "games-sub-tabs" in _ids(games_tab.render_games_tab())
    content = _open(_app(), "key_shops", **_any_discount("key_shops"))[f"{ident}-content"]["children"]

    assert _shown(content[0]) == ["5 ofertas · los mayores descuentos primero"]
    assert _shown(content[2])[:1] == ["En pantalla: las tiendas que compara IsThereAnyDeal. "]
    assert _links(content[2]) == ["https://isthereanydeal.com"]


def test_the_files_that_need_a_key_are_read_by_the_subtab_and_watched_only_once_they_exist() -> None:
    """The standing rule: a keyed file joins the Key Shops table when it is there and no API answer depends on a key the user may not have set.

    Its freshness entry needs the file itself (T-394 (1)): a file that stayed after its key was gone grew old inside the table
    and nothing named it.
    """
    from src.services.data_loader import GAMES_SOURCES_CONFIG
    from src.watchers.data_freshness_watcher import SOURCE_FILES

    keyed = (f"{fanatical.OUTPUT_NAME}.json", f"{itad.OUTPUT_NAME}.json")
    assert games_tab.GAME_TRACKERS["key_shops"]["more_files"] == keyed  # merged by the subtab, each one only once it is on disk
    assert set(games_tab.GAME_TRACKERS["key_shops"]["repos"]) == {"key_shop_deals.json", *keyed}
    api_files = {Path(source["path"]).name for source in GAMES_SOURCES_CONFIG.values()}
    watched = {source["path"]: source for source in SOURCE_FILES}
    assert "key_shop_deals.json" in api_files and "games/key_shop_deals.json" in watched  # the keyless tracker of the same subtab is wired like any other
    assert not set(keyed) & api_files  # never in the API: what they hold was read with the user's key
    for name in keyed:
        assert watched[f"games/{name}"]["requires"] == f"games/{name}"  # watched, but only while the file is there


def test_a_source_without_its_key_is_not_missed(root, caplog) -> None:
    """No FANATICAL_API_KEY: games_get_fanatical writes nothing, and the subtab carries on with the shops it has."""
    with caplog.at_level("INFO"):
        response = _open(_app(), "key_shops", **_any_discount("key_shops"))
    content = response[f"{_ident('key_shops')}-content"]["children"]

    assert _shown(content[0]) == ["3 ofertas · los mayores descuentos primero"]
    assert {row[1] for row in _rows(_of_type(content[1], "Table")[0])} == {"Instant Gaming"}
    assert _shown(content[2]) == KEY_SHOP_NOTE
    assert "fanatical_deals.json" not in caplog.text  # not a word about a file that was never meant to be there
    assert response[f"{_ident('key_shops')}-rendered"]["data"] is True


def test_a_source_file_that_cannot_be_read_is_left_out_while_the_others_are_shown(root, caplog) -> None:
    (root / "key_shop_deals.json").write_text("{not json", encoding="utf-8")
    (root / "fanatical_deals.json").write_text(json.dumps(_fanatical_records(), ensure_ascii=False), encoding="utf-8")
    ident = _ident("key_shops")

    with caplog.at_level("ERROR"):
        content = _open(_app(), "key_shops", **_any_discount("key_shops"))[f"{ident}-content"]["children"]

    assert _shown(content[0]) == ["5 ofertas · los mayores descuentos primero"]  # what could be read is shown
    assert {row[1] for row in _rows(_of_type(content[1], "Table")[0])} == {"Fanatical"}
    assert "key_shop_deals.json" in caplog.text  # and the file that could not says so

    (root / "key_shop_deals.json").write_text(json.dumps(RECORDS["key_shops"](), ensure_ascii=False), encoding="utf-8")
    (root / "fanatical_deals.json").write_text("{not json", encoding="utf-8")
    content = _open(_app(), "key_shops", **_any_discount("key_shops"))[f"{ident}-content"]["children"]
    assert _shown(content[0]) == ["3 ofertas · los mayores descuentos primero"]  # the other way round


def _that_cannot_say_whether_it_is_there(path: Path, error: BaseException):
    """A repository of the tab whose ``is_available()`` raises ``error``: ``Path.exists()`` does that in Python 3.11 on a path it may not stat."""
    repository = games_tab.GamesRepository(str(path))

    def is_available() -> bool:
        raise error

    repository.is_available = is_available
    return repository


def _key_shops_whose_first_file_cannot_be_asked_for(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The key shops with their file of Instant Gaming unreadable before it is opened, and with the file of Fanatical there."""
    (root / "fanatical_deals.json").write_text(json.dumps(_fanatical_records(), ensure_ascii=False), encoding="utf-8")
    monkeypatch.setitem(games_tab.GAME_TRACKERS["key_shops"]["repos"], "key_shop_deals.json", _that_cannot_say_whether_it_is_there(root / "key_shop_deals.json", PermissionError(13, "Permission denied")))


DENIED_LINE = "Error (tiendas de claves tracker, key_shop_deals.json): PermissionError: [Errno 13] Permission denied"


def test_a_repository_that_cannot_say_whether_its_file_is_there_says_so_and_is_left_out(root, monkeypatch, caplog) -> None:
    """``is_available()`` raises for one file of a tracker: the error line is left and the frame holds the other files (T-422).

    The question stood before the ``try`` whose comment calls it broad by design, so its failure reached nobody and
    took the whole load of the subtab with it.
    """
    _key_shops_whose_first_file_cannot_be_asked_for(root, monkeypatch)

    with caplog.at_level(logging.ERROR, logger=games_tab.__name__):
        frame, not_renewed = games_tab._tracker_frame("key_shops")

    assert frame is not None and set(frame["shop"]) == {"Fanatical"}
    assert not_renewed == {}
    assert [record.getMessage() for record in caplog.records if record.name == games_tab.__name__] == [DENIED_LINE]


def test_the_subtab_shows_what_it_could_read_when_a_repository_cannot_say_whether_its_file_is_there(root, monkeypatch, caplog) -> None:
    """Through its controller, as the browser asks for it: the table of the shops that answered, and the line of the one that did not (T-422)."""
    _key_shops_whose_first_file_cannot_be_asked_for(root, monkeypatch)
    ident = _ident("key_shops")

    with caplog.at_level(logging.ERROR, logger=games_tab.__name__):
        response = _open(_app(), "key_shops", **_any_discount("key_shops"))

    content = response[f"{ident}-content"]["children"]
    assert _shown(content[0]) == ["5 ofertas · los mayores descuentos primero"]  # what could be read is shown
    assert {row[1] for row in _rows(_of_type(content[1], "Table")[0])} == {"Fanatical"}
    assert response[f"{ident}-rendered"]["data"] is True
    logged = [record.getMessage() for record in caplog.records if record.name == games_tab.__name__]
    assert [line for line in logged if "key_shop_deals.json" in line] == [DENIED_LINE]  # the layout's own load of the four sources says its lines before it


def test_when_no_key_shop_file_can_be_read_the_subtab_says_so(tmp_path, monkeypatch) -> None:
    _only_tracker_file(tmp_path, monkeypatch)
    (tmp_path / "key_shop_deals.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "fanatical_deals.json").write_text("[{not json", encoding="utf-8")
    ident = _ident("key_shops")

    response = _open(_app(), "key_shops")

    assert _shown(response[f"{ident}-content"]["children"]) == ["No se pudieron cargar los datos de tiendas de claves, o no hay datos todavía."]
    assert response[f"{ident}-rendered"]["data"] is False


def test_an_empty_file_is_a_quiet_state_not_an_error(tmp_path, monkeypatch) -> None:
    _only_tracker_file(tmp_path, monkeypatch, "key_shop_deals.json")
    (tmp_path / "key_shop_deals.json").write_text("[]", encoding="utf-8")
    ident = _ident("key_shops")

    response = _open(_app(), "key_shops")

    assert _shown(response[f"{ident}-content"]["children"]) == ["Ninguna tienda de claves tiene ofertas ahora mismo.", *games_tab.GAME_TRACKERS["key_shops"]["note"](pd.DataFrame())]
    assert response[f"{ident}-platform"]["options"] == []
    assert response[f"{ident}-rendered"]["data"] is True


# --- A file that needs a key and that nothing renews any more (T-394) ---
# The file a keyed source wrote stays after its key is gone: nothing deletes it and nothing rewrites it. Once its
# items are older than the threshold the freshness watcher holds for a key-shop file, the table leaves it out.
THREE_DAYS_BEFORE = "2026-11-25T06:00:00+00:00"
STALE_LINE = "⚠ Sin renovar y fuera de la tabla: {source} (visto por última vez el 2026-11-25, hace 3 días). Sus ofertas pueden haber terminado: con su clave configurada de nuevo, la tienda vuelve a la tabla."
KEYED_SOURCES = [("fanatical_deals.json", _fanatical_records, "Fanatical"), ("isthereanydeal_deals.json", _itad_records, "IsThereAnyDeal")]


def _stamped(records: list[dict], moment: str) -> list[dict]:
    """The records as the run at ``moment`` wrote them."""
    return [dict(record, first_detected_at=moment, last_seen_at=moment) for record in records]


def _shops_on_screen(content: list, position: int) -> set[str]:
    return {row[1] for row in _rows(_of_type(content[position], "Table")[0])}


@pytest.mark.parametrize(("file_name", "records", "source"), KEYED_SOURCES)
def test_a_keyed_file_that_nothing_renews_is_left_out_and_the_line_says_so(root, file_name, records, source) -> None:
    """Its key is gone, the file of the run that had it is still there, and its items are days old (T-394).

    The table shows the deals of now: a record last seen three days ago is not one of them. The file is left out
    of the merge, never deleted, and a line above the table names the source and the day it was last seen.
    """
    stale = json.dumps(_stamped(records(), THREE_DAYS_BEFORE), ensure_ascii=False)
    (root / file_name).write_text(stale, encoding="utf-8")
    ident = _ident("key_shops")

    response = _open(_app(), "key_shops", **_any_discount("key_shops"))
    content = response[f"{ident}-content"]["children"]

    assert _shown(content[0]) == [STALE_LINE.format(source=source)]
    assert _shown(content[1]) == ["3 ofertas · los mayores descuentos primero"]  # Instant Gaming alone
    assert _shops_on_screen(content, 2) == {"Instant Gaming"}
    assert _shown(content[3]) == KEY_SHOP_NOTE  # the note names the sources on screen: the other one is not promised
    assert {option["value"] for option in response[f"{ident}-platform"]["options"]} == {"PC", "PC & Mac"}  # no platform only its records name
    assert response[f"{ident}-rendered"]["data"] is True
    assert (root / file_name).read_text(encoding="utf-8") == stale  # nothing is deleted in production


@pytest.mark.parametrize(("seen_at", "left_out"), [("2026-11-27T04:00:00+00:00", True), ("2026-11-27T04:01:00+00:00", False)], ids=["26 hours", "25 hours 59 minutes"])
def test_a_keyed_file_goes_stale_when_the_watcher_would_call_it_stale(root, seen_at, left_out) -> None:
    """26 hours, the threshold of the watcher, counted from the newest item: stale at it, current one minute under."""
    (root / "fanatical_deals.json").write_text(json.dumps(_stamped(_fanatical_records(), seen_at), ensure_ascii=False), encoding="utf-8")
    ident = _ident("key_shops")

    content = _open(_app(), "key_shops", **_any_discount("key_shops"))[f"{ident}-content"]["children"]

    shops = _shops_on_screen(content, 2 if left_out else 1)
    assert ("Fanatical" in shops) is not left_out
    assert _shown(content[0])[0].startswith("⚠ Sin renovar") is left_out  # a line only when something was left out


def test_with_only_a_keyed_file_that_nothing_renews_the_subtab_says_why_it_has_no_table(tmp_path, monkeypatch) -> None:
    _only_tracker_file(tmp_path, monkeypatch)
    (tmp_path / "fanatical_deals.json").write_text(json.dumps(_stamped(_fanatical_records(), THREE_DAYS_BEFORE), ensure_ascii=False), encoding="utf-8")
    ident = _ident("key_shops")

    assert "games-sub-tabs" in _ids(games_tab.render_games_tab())  # the file is there, so the subtabs are shown
    response = _open(_app(), "key_shops")
    content = response[f"{ident}-content"]["children"]

    assert _shown(content) == [STALE_LINE.format(source="Fanatical"), "No se pudieron cargar los datos de tiendas de claves, o no hay datos todavía."]
    assert response[f"{ident}-rendered"]["data"] is False  # the next visit asks again
    assert f"{ident}-platform" not in response


def test_a_keyed_file_whose_items_carry_no_stamp_is_dated_by_the_day_it_was_written(root) -> None:
    """As the watcher dates a file whose items it cannot: by the file alone."""
    records = [{key: value for key, value in record.items() if key not in ("first_detected_at", "last_seen_at")} for record in _fanatical_records()]
    path = root / "fanatical_deals.json"
    path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    ident = _ident("key_shops")
    today = pd.Timestamp(NOW).timestamp()

    os.utime(path, (today - 3 * 24 * 3600,) * 2)  # written three days ago
    content = _open(_app(), "key_shops", **_any_discount("key_shops"))[f"{ident}-content"]["children"]
    assert _shops_on_screen(content, 2) == {"Instant Gaming"} and _shown(content[0]) == [STALE_LINE.format(source="Fanatical")]

    os.utime(path, (today - 3600,) * 2)  # written an hour ago
    content = _open(_app(), "key_shops", **_any_discount("key_shops"))[f"{ident}-content"]["children"]
    assert _shops_on_screen(content, 1) == {"Instant Gaming", "Fanatical"} and _shown(content[0]) == ["8 ofertas · los mayores descuentos primero"]


def test_a_file_that_nothing_can_date_is_not_called_stale(tmp_path) -> None:
    """No stamp on its items and no date on the file: the helper says None, and the subtab shows the file rather than guess."""
    gone = SimpleNamespace(data_path=tmp_path / "fanatical_deals.json")  # no file there: nothing to date it by

    assert games_tab._items_last_seen([{"title": "A deal", "last_seen_at": None}], gone) is None
    assert games_tab._items_last_seen([], gone) is None


def test_a_file_with_the_stamps_of_before_next_to_those_of_today_is_dated_by_its_newest_item(tmp_path) -> None:
    """Mixed (T-427): a run keeps the first sighting of a known record as the file wrote it, so the file of a tracker holds the
    stamps of before, without their zone, next to the stamps of today. The file is dated by its newest item whichever class that
    one is in, and a stamp without its zone is UTC: read as the clock of Madrid, the bare stamp here would be an hour older than
    the other, and the file would be dated by that one."""
    gone = SimpleNamespace(data_path=tmp_path / "fanatical_deals.json")  # no file there: only the stamps date it
    newest = pd.Timestamp("2026-11-25 06:00", tz="UTC")
    bare_is_newest = [{"last_seen_at": "2026-11-25T06:00:00"}, {"last_seen_at": "2026-11-25T05:30:00+00:00"}]
    zoned_is_newest = [{"last_seen_at": "2026-11-25T05:30:00"}, {"last_seen_at": "2026-11-25T07:00:00+01:00"}]
    one_instant_in_two_ways = [{"last_seen_at": "2026-11-25T06:00:00"}, {"last_seen_at": "2026-11-25T07:00:00+01:00"}]

    assert games_tab._items_last_seen(bare_is_newest, gone) == newest
    assert games_tab._items_last_seen(zoned_is_newest, gone) == newest
    assert games_tab._items_last_seen(one_instant_in_two_ways, gone) == newest


def test_the_threshold_of_a_keyed_file_is_the_one_the_watcher_holds() -> None:
    """The tab keeps a constant of its own (the dashboard imports no watcher): this pins it to the registry."""
    from src.watchers.data_freshness_watcher import SOURCE_FILES

    entries = {source["path"]: source for source in SOURCE_FILES}
    keyed = {f"games/{file_name}" for file_name, _records, _source in KEYED_SOURCES}
    # The entry of a keyed file itself, the day it has one; until then the one of the file with the same records
    watched = [entries[path] for path in keyed & entries.keys()] or [entries["games/key_shop_deals.json"]]

    for entry in watched:
        assert games_tab.KEYED_FILE_STALE_AFTER_HOURS == entry["warn_hours"] == entry["content_warn_hours"]


# --- The app ---
def test_the_standalone_app_registers_the_controllers(root) -> None:
    app = games_tab.build_test_app()  # python -m src.web.dashboard.components.games_tab

    assert len(app._callback_list) == 3
    assert {cb["output"] for cb in app._callback_list} == {_controller(_app(), key)["output"] for key in TRACKER_TABS}


def test_the_dashboard_app_wires_the_controllers() -> None:
    """In the real app the three controllers are registered once, and nothing else writes what they write."""
    from src.web.dashboard import app as dashboard_app

    every_output = [part.rsplit(".", 1)[0] for cb in dashboard_app.app._callback_list for part in (cb["output"][2:-2].split("...") if cb["output"].startswith("..") else [cb["output"]])]
    tracker_outputs = [f"{_ident(key)}-{ending}" for key in TRACKER_TABS for ending in ("content", "platform", "rendered")]

    assert [every_output.count(ident) for ident in tracker_outputs] == [1] * 9  # one writer per Output id: no "Duplicate callback outputs" in the browser
    assert {cb["output"] for cb in dashboard_app.app._callback_list if f"{_ident('gift_cards')}-content" in cb["output"]} == {_controller(_app(), "gift_cards")["output"]}
