"""The Games tables read the columns the ETLs write (T-155).

deals.json carries price, discount and published, and bundles.json / humblebundles.json carry the list games and
end_date. The loaders looked for other names, so the tables showed N/A and "$0.00" all over and sorted on nothing.
The bundles of GG.deals (T-405) join the same table from the file their ETL writes, with the credit its terms ask for.
Fixtures only: the loaders read files written under tmp_path, never data/.
"""

import ast
import inspect
import json
import logging
import re
import warnings
from pathlib import Path
from types import SimpleNamespace

import dash
import dash_bootstrap_components as dbc
import pandas as pd
import pytest
from dash import html

from src.etl.games import games_get_ggdeals_bundles as ggdeals
from src.web.dashboard.components import games_tab

REPO_ROOT = Path(__file__).resolve().parents[3]

DEALS = [
    {"title": "Cheap at 93 percent", "link": "https://example.invalid/1", "store": "Fanatical", "price": "0.47", "discount": "-93%", "published": "2026-07-22T00:06:05.000Z"},
    {"title": "Free of a discount", "link": "https://example.invalid/2", "store": "Steam", "price": "19.99", "discount": None, "published": "2026-07-21T23:30:00.000Z"},
    {"title": "Everything off", "link": "https://example.invalid/3", "store": "GOG", "price": "0", "discount": "-100%", "published": "2026-07-20T10:00:00.000Z"},
    {"title": "Undated", "link": "https://example.invalid/4", "store": "GOG", "price": "5", "discount": "-50%", "published": None},
]
BUNDLES = [
    {"title": "Bundle of two", "link": "https://example.invalid/b1", "price": "10.0", "published": "2026-07-22T10:00:00.000Z", "games": ["Alpha", "Beta"]},
    {"title": "Old bundle", "link": "https://example.invalid/b2", "price": "5.0", "published": "2026-06-01T10:00:00.000Z", "games": []},
]
HUMBLE = [
    {"title": "Humble choice", "link": "https://example.invalid/h1", "price": "Pay what you want", "end_date": "2026-12-11T14:05:39.862597+00:00", "games": ["A", "B", "C"], "type": "bundle"},
    {"title": "Humble ended", "link": "https://example.invalid/h2", "price": "Pay what you want", "end_date": "2026-07-01T17:00:00+00:00", "games": ["A", "B"], "type": "bundle"},
]
KEYS = ["deals", "giveaways", "bundles", "trending"]
NOW = pd.Timestamp("2026-11-27 19:00", tz="UTC")


@pytest.fixture
def fresh_games_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """The module keeps what it loaded in two dicts; each test starts without any."""
    monkeypatch.setattr(games_tab, "ALL_GAMES_DATA", {key: pd.DataFrame() for key in KEYS})
    monkeypatch.setattr(games_tab, "DATA_LOADED_SUCCESSFULLY", dict.fromkeys(KEYS, False))


def _texts(node) -> list[str]:
    """Every string and number a Dash component tree shows, in document order."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, (int, float)):
        return [str(node)]
    if isinstance(node, (list, tuple)):
        return [text for child in node for text in _texts(child)]
    children = getattr(node, "children", None)
    return _texts(children) if children is not None else []


def _table(node):
    """The table inside what a subtab renders: a source that went quiet puts a note first, and a credit line may come last."""
    return next(part for part in node if isinstance(part, dbc.Table)) if isinstance(node, list) else node


def _anchors(node) -> list:
    """Every link of a component tree, in document order."""
    if isinstance(node, html.A):
        return [node]
    if isinstance(node, (list, tuple)):
        return [link for child in node for link in _anchors(child)]
    children = getattr(node, "children", None)
    return _anchors(children) if children is not None else []


def _serialized_anchors(node) -> list[dict]:
    """Every link of a layout as Dash serializes it for the browser."""
    if isinstance(node, dict):
        return ([node] if node.get("type") == "A" else []) + _serialized_anchors(node.get("props", {}).get("children"))
    if isinstance(node, list):
        return [link for child in node for link in _serialized_anchors(child)]
    return []


def _bundle_files(monkeypatch: pytest.MonkeyPatch, tmp_path, names: list[str]) -> None:
    for name, rows in (("bundles.json", BUNDLES), ("humblebundles.json", HUMBLE)):
        if name in names:
            (tmp_path / name).write_text(json.dumps(rows), encoding="utf-8")
    monkeypatch.setattr(games_tab, "get_data_path", lambda domain, name: str(tmp_path / name))


def test_deals_show_the_price_the_discount_and_the_published_day(monkeypatch: pytest.MonkeyPatch, fresh_games_data) -> None:
    monkeypatch.setattr(games_tab, "deals_repo", SimpleNamespace(get=lambda: {"results": DEALS}))

    games_tab.load_deals_data()

    frame = games_tab.ALL_GAMES_DATA["deals"]
    assert frame["title"].tolist() == ["Cheap at 93 percent", "Free of a discount", "Everything off", "Undated"]  # newest first
    assert frame["price_new_numeric"].tolist() == [0.47, 19.99, 0.0, 5.0]
    assert frame["price_old_numeric"].isna().tolist() == [False, True, True, False]  # told by price and discount
    assert frame["price_old_numeric"].dropna().round(2).tolist() == [6.71, 10.0]
    assert frame["currency"].tolist() == ["EUR"] * 4  # the ES/EUR feed; the file predates the ETL writing the currency


def test_the_deals_table_has_no_dollar_zero_where_it_knows_nothing(fresh_games_data) -> None:
    games_tab.DATA_LOADED_SUCCESSFULLY["deals"] = True
    games_tab.ALL_GAMES_DATA["deals"] = pd.DataFrame(
        {
            "title": ["With a discount", "Without one", "Undated"],
            "link": "https://example.invalid/",
            "store": "Steam",
            "price_new_numeric": [2.0, 2.0, 2.0],
            "price_old_numeric": [10.0, float("nan"), 10.0],
            "discount_numeric": [80.0, float("nan"), 50.0],
            "published_date": [pd.Timestamp("2026-07-21T23:30:00Z"), pd.Timestamp("2026-07-01T10:00:00Z"), pd.NaT],
        }
    )

    cells = _texts(_table(games_tab.render_deals_sub_tab(games_tab.ALL_GAMES_DATA["deals"], now=NOW)))

    assert cells[:6] == ["Título", "Tienda", "Precio nuevo", "Precio anterior", "Descuento", "Publicado"]
    assert cells[6:12] == ["With a discount", "Steam", "€2.00", "€10.00", "80%", "2026-07-22"]  # 23:30 UTC is already the next day in Spain
    assert cells[12:18] == ["Without one", "Steam", "€2.00", "N/A", "N/A", "2026-07-01"]
    assert cells[18:24] == ["Undated", "Steam", "€2.00", "€10.00", "50%", "N/A"]


def test_bundles_count_their_games_and_share_one_timeline(monkeypatch: pytest.MonkeyPatch, fresh_games_data, tmp_path) -> None:
    _bundle_files(monkeypatch, tmp_path, ["bundles.json", "humblebundles.json"])

    games_tab.load_bundles_data()

    frame = games_tab.ALL_GAMES_DATA["bundles"]
    assert frame["title"].tolist() == ["Humble choice", "Bundle of two", "Humble ended", "Old bundle"]  # newest end, else newest publication
    assert frame["game_count_numeric"].tolist() == [3, 2, 2, 0]
    assert frame["store"].tolist() == ["Humble Bundle", "Varios", "Humble Bundle", "Varios"]

    cells = _texts(_table(games_tab.render_bundles_sub_tab(frame, now=NOW)))
    assert cells[:5] == ["Título", "Tienda", "Precio", "Nº de juegos", "Caduca"]
    assert cells[5:10] == ["Humble choice", "Humble Bundle", "Pay what you want", "3", "2026-12-11"]
    assert cells[10:15] == ["Bundle of two", "Varios", "€10.00", "2", "N/A"]  # the source gives no end date


def test_prices_wear_the_currency_of_their_source(monkeypatch: pytest.MonkeyPatch, fresh_games_data, tmp_path) -> None:
    """The feeds are the ES/EUR ones ("10,80 €"): the dollar sign the tables wore was a guess."""
    rows = [
        {"title": "Priced in dollars", "link": "https://example.invalid/d", "price": "$5.99", "end_date": "2026-12-08T05:00:00.000Z", "games": ["A"], "type": "games"},
        {"title": "Euro bundle", "link": "https://example.invalid/e", "price": 10.0, "published": "2026-11-27T10:00:00Z", "games": ["A"], "currency": "EUR"},
    ]
    (tmp_path / "bundles.json").write_text(json.dumps(rows[1:]), encoding="utf-8")
    (tmp_path / "humblebundles.json").write_text(json.dumps(rows[:1]), encoding="utf-8")
    monkeypatch.setattr(games_tab, "get_data_path", lambda domain, name: str(tmp_path / name))

    games_tab.load_bundles_data()

    frame = games_tab.ALL_GAMES_DATA["bundles"].set_index("title")
    priced = _texts(games_tab.render_bundles_sub_tab(frame.loc[["Priced in dollars"]].reset_index(), now=NOW))
    euro = _texts(games_tab.render_bundles_sub_tab(frame.loc[["Euro bundle"]].reset_index(), now=NOW))
    assert priced[5:10] == ["Priced in dollars", "Humble Bundle", "$5.99", "1", "2026-12-08"]  # the date the page states
    assert euro[5:10] == ["Euro bundle", "Varios", "€10.00", "1", "N/A"]


def test_humble_rows_show_their_own_count_and_no_invented_date(monkeypatch: pytest.MonkeyPatch, fresh_games_data, tmp_path) -> None:
    """Humble lists its first eleven items and states the count; a date the page did not give stays empty."""
    rows = [
        {"title": "Twenty-two items", "link": "https://example.invalid/a", "price": "Pay what you want", "end_date": None, "items_count": 22, "games": [f"Game {i}" for i in range(11)], "type": "games"},
        {"title": "Counted by the list", "link": "https://example.invalid/b", "price": "Pay what you want", "end_date": "2026-12-03T05:00:00.000Z", "items_count": None, "games": ["A", "B"], "type": "books"},
    ]
    (tmp_path / "humblebundles.json").write_text(json.dumps(rows), encoding="utf-8")
    monkeypatch.setattr(games_tab, "get_data_path", lambda domain, name: str(tmp_path / name))

    games_tab.load_bundles_data()

    frame = games_tab.ALL_GAMES_DATA["bundles"].set_index("title")
    cells = {title: _texts(games_tab.render_bundles_sub_tab(frame.loc[[title]].reset_index(), now=NOW))[5:10] for title in frame.index}
    assert cells["Twenty-two items"] == ["Twenty-two items", "Humble Bundle", "Pay what you want", "22", "N/A"]
    assert cells["Counted by the list"] == ["Counted by the list", "Humble Bundle", "Pay what you want", "2", "2026-12-03"]


def test_one_bundle_file_is_enough(monkeypatch: pytest.MonkeyPatch, fresh_games_data, tmp_path) -> None:
    _bundle_files(monkeypatch, tmp_path, ["humblebundles.json"])

    games_tab.load_bundles_data()

    assert games_tab.ALL_GAMES_DATA["bundles"]["title"].tolist() == ["Humble choice", "Humble ended"]
    assert games_tab.DATA_LOADED_SUCCESSFULLY["bundles"] is True


def test_without_bundle_files_the_tab_says_so(monkeypatch: pytest.MonkeyPatch, fresh_games_data, tmp_path) -> None:
    _bundle_files(monkeypatch, tmp_path, [])

    games_tab.load_bundles_data()

    assert games_tab.DATA_LOADED_SUCCESSFULLY["bundles"] is False
    assert "Sin datos de packs" in " ".join(_texts(games_tab.render_bundles_sub_tab(games_tab.ALL_GAMES_DATA["bundles"])))


def test_a_hundred_bundles_fit_in_the_table(fresh_games_data) -> None:
    """Fifty rows hid the IsThereAnyDeal bundles behind Humble's 58 dated ones."""
    games_tab.DATA_LOADED_SUCCESSFULLY["bundles"] = True
    frame = pd.DataFrame({"title": [f"Bundle {i}" for i in range(96)], "store": "Humble Bundle", "game_count_numeric": 1, "expiry_date": pd.NaT, "published_date": NOW})

    rows = _texts(_table(games_tab.render_bundles_sub_tab(frame, now=NOW)))

    assert "Bundle 95" in rows
    assert len([text for text in rows if text.startswith("Bundle ")]) == 96


# --- The bundles of GG.deals (T-405): a third file of the Packs table, with the credit its terms ask for ---


def _ggdeals_tier(price: str, *titles: str) -> dict:
    """A tier as the API states it: a price with two decimals, the currency, and the games it holds."""
    return {"price": price, "currency": "EUR", "gamesCount": None, "games": [{"title": title, "url": f"https://gg.deals/game/{title.lower().replace(' ', '-')}/"} for title in titles]}


def _ggdeals_file(*bundles: dict) -> str:
    """The file as the ETL writes it: one record per bundle, built by the ETL itself and stamped as a run stamps them."""
    records = [record for record in map(ggdeals.build_record, bundles) if record is not None]
    return json.dumps(ggdeals.stamp(records, [], NOW.isoformat()))


# Two bundles written by hand from what the documentation of the API describes (no key exists): one with two tiers and an
# article that presents it, one with a single tier and no article
GG_BUNDLES = (
    {"title": "Indie Gems Bundle", "url": "https://gg.deals/news/indie-gems-bundle/", "dateFrom": "2026-11-26 10:00:00", "dateTo": "2026-12-15 23:59:59", "tiers": [_ggdeals_tier("1.49", "Aldrin's Reach", "Bright Harbor"), _ggdeals_tier("7.99", "Bright Harbor", "Cinder Peaks")]},
    {"title": "Build Your Own Winter Bundle", "url": None, "dateFrom": "2026-11-27 08:00:00", "dateTo": None, "tiers": [_ggdeals_tier("2.99", "Driftwood Vale", "Ember Line", "Frost Hollow")]},
)


def _packs(stores: list[str], published: list | None = None) -> pd.DataFrame:
    """A frame of one pack per store, named by its number, as ``load_bundles_data`` leaves it."""
    games_tab.DATA_LOADED_SUCCESSFULLY["bundles"] = True
    return pd.DataFrame(
        {
            "title": [f"Pack {number}" for number in range(len(stores))],
            "link": [None] * len(stores),
            "store": stores,
            "currency": "EUR",
            "game_count_numeric": 1,
            "expiry_date": pd.NaT,
            "published_date": published if published is not None else NOW,
        }
    )


def test_the_bundles_of_ggdeals_join_the_packs_table_as_the_etl_writes_them(monkeypatch: pytest.MonkeyPatch, fresh_games_data, tmp_path) -> None:
    _bundle_files(monkeypatch, tmp_path, ["bundles.json"])
    (tmp_path / "ggdeals_bundles.json").write_text(_ggdeals_file(*GG_BUNDLES), encoding="utf-8")

    games_tab.load_bundles_data()

    frame = games_tab.ALL_GAMES_DATA["bundles"].set_index("title")
    assert len(frame) == 4  # the two of IsThereAnyDeal's feed and the two of GG.deals
    rendered = {title: _table(games_tab.render_bundles_sub_tab(frame.loc[[title]].reset_index(), now=NOW)) for title in ("Indie Gems Bundle", "Build Your Own Winter Bundle")}
    assert _texts(rendered["Indie Gems Bundle"])[5:10] == ["Indie Gems Bundle", "GG.deals", "€1.49", "3", "2026-12-16"]  # the lowest tier; 23:59:59 UTC on the 15th is already the 16th in Spain
    assert _texts(rendered["Build Your Own Winter Bundle"])[5:10] == ["Build Your Own Winter Bundle", "GG.deals", "€2.99", "3", "N/A"]  # no end is known

    (article,) = _anchors(rendered["Indie Gems Bundle"])
    assert (article.href, article.target, article.children) == ("https://gg.deals/news/indie-gems-bundle/", "_blank", "Indie Gems Bundle")  # exactly as the API gives it
    (none,) = _anchors(rendered["Build Your Own Winter Bundle"])
    assert none.children == "Build Your Own Winter Bundle" and (none.href is None or pd.isna(none.href))  # still a row, with no article to open


def test_a_pack_whose_record_states_no_store_takes_the_store_of_its_file(monkeypatch: pytest.MonkeyPatch, fresh_games_data, tmp_path) -> None:
    """The store of a file is the store of every pack in it. Under pandas 3 the chained ``fillna(inplace=True)`` wrote to a copy: the pack kept no store and showed none."""
    _bundle_files(monkeypatch, tmp_path, [])
    records = json.loads(_ggdeals_file(*GG_BUNDLES))
    records[1]["store"] = None
    (tmp_path / "ggdeals_bundles.json").write_text(json.dumps(records), encoding="utf-8")

    games_tab.load_bundles_data()

    frame = games_tab.ALL_GAMES_DATA["bundles"]
    assert frame["store"].tolist() == ["GG.deals", "GG.deals"]
    row = frame.set_index("title").loc[["Build Your Own Winter Bundle"]].reset_index()
    assert _texts(_table(games_tab.render_bundles_sub_tab(row, now=NOW)))[5:10] == ["Build Your Own Winter Bundle", "GG.deals", "€2.99", "3", "N/A"]


def test_a_file_whose_records_state_no_store_is_loaded_under_the_store_of_its_file(monkeypatch: pytest.MonkeyPatch, fresh_games_data, tmp_path) -> None:
    """A ``store`` column with nothing in it reads as numbers: filling it in place raised ``Invalid value 'GG.deals' for dtype 'float64'`` and the loader dropped the whole file."""
    _bundle_files(monkeypatch, tmp_path, [])
    records = json.loads(_ggdeals_file(*GG_BUNDLES))
    for record in records:
        record["store"] = None
    (tmp_path / "ggdeals_bundles.json").write_text(json.dumps(records), encoding="utf-8")

    games_tab.load_bundles_data()

    assert games_tab.DATA_LOADED_SUCCESSFULLY["bundles"] is True
    assert games_tab.ALL_GAMES_DATA["bundles"]["store"].tolist() == ["GG.deals", "GG.deals"]


def test_loading_a_file_that_states_the_store_writes_to_the_frame_not_to_a_copy(monkeypatch: pytest.MonkeyPatch, fresh_games_data, tmp_path) -> None:
    """GG.deals is the first bundle file with a ``store`` column, so the branch that fills a gap in it runs on every load: ``df["store"].fillna(..., inplace=True)`` wrote to a copy and pandas warned each time."""
    _bundle_files(monkeypatch, tmp_path, [])
    (tmp_path / "ggdeals_bundles.json").write_text(_ggdeals_file(*GG_BUNDLES), encoding="utf-8")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        games_tab.load_bundles_data()

    chained = [warning for warning in caught if issubclass(warning.category, pd.errors.ChainedAssignmentError)]
    assert chained == [] and len(games_tab.ALL_GAMES_DATA["bundles"]) == 2


def test_the_credit_of_ggdeals_is_a_link_under_the_table_and_only_while_one_of_its_bundles_is_on_it(fresh_games_data) -> None:
    rendered = games_tab.render_bundles_sub_tab(_packs(["Varios", "GG.deals"]), now=NOW)

    assert [type(part) for part in rendered] == [dbc.Table, html.P]  # the table, then the credit: nothing went quiet
    assert _texts(rendered[1]) == ["Datos de packs de ", "GG.deals"]
    (link,) = _anchors(rendered[1])
    assert (link.href, link.target, link.rel) == ("https://gg.deals/", "_blank", "noopener")  # its terms ask for the link; the tab opens in its own

    others = games_tab.render_bundles_sub_tab(_packs(["Varios", "Humble Bundle"]), now=NOW)
    assert isinstance(others, dbc.Table) and "GG.deals" not in _texts(others)  # none of its bundles: a table alone, as before
    late = games_tab.render_bundles_sub_tab(_packs(["Humble Bundle"] * 100 + ["GG.deals"]), now=NOW)
    assert isinstance(late, dbc.Table) and "GG.deals" not in _texts(late)  # its only bundle is the row after the hundred shown


def test_the_browser_receives_the_credit_as_a_link_that_opens_in_a_tab_of_its_own(fresh_games_data) -> None:
    """The component tree says ``rel="noopener"``; what matters is the layout Dash sends the browser, where the page itself is an empty root."""
    app = dash.Dash(__name__)
    app.layout = games_tab.render_bundles_sub_tab(_packs(["GG.deals"]), now=NOW)

    sent = app.server.test_client().get("/_dash-layout").get_json()

    anchors = [link["props"] for link in _serialized_anchors(sent)]
    # In document order: the title of the pack, then the credit under the table
    assert anchors == [{"children": "Pack 0", "href": None, "target": "_blank"}, {"children": "GG.deals", "href": "https://gg.deals/", "rel": "noopener", "target": "_blank"}]


def test_a_bundle_of_ggdeals_from_today_does_not_pass_a_feed_that_went_quiet(fresh_games_data) -> None:
    """The note over the table is about IsThereAnyDeal's feed. GG.deals dates its bundles and prices them in euros as well: left in, a bundle of today there would pass a feed that went quiet."""
    rendered = games_tab.render_bundles_sub_tab(_packs(["Varios", "GG.deals"], published=[pd.Timestamp("2026-11-10T10:00:00Z"), NOW - pd.Timedelta(hours=3)]), now=NOW)

    assert [type(part) for part in rendered] == [html.Div, dbc.Table, html.P]
    assert _texts(rendered[0]) == ["⚠ El pack más reciente es del 2026-11-10 (hace 17 días): la fuente lleva tiempo sin novedades."]
    # On its own GG.deals raises no note: whether its file is still renewed is for the freshness watcher to say
    stale = games_tab.render_bundles_sub_tab(_packs(["GG.deals"], published=[pd.Timestamp("2026-07-01T10:00:00Z")]), now=NOW)
    assert [type(part) for part in stale] == [dbc.Table, html.P]


def test_the_bundles_of_ggdeals_are_read_by_the_tab_and_never_served_by_the_api() -> None:
    """The standing rule for a file that needs a key: the subtab merges it when it is on disk, and no API answer depends on a key the user may not have set."""
    from src.services.data_loader import GAMES_SOURCES_CONFIG

    api_files = {Path(source["path"]).name for source in GAMES_SOURCES_CONFIG.values()}
    assert "ggdeals_bundles.json" not in api_files


def test_the_standalone_app_names_every_bundle_file_the_loader_reads(monkeypatch: pytest.MonkeyPatch, fresh_games_data, tmp_path, caplog) -> None:
    """``python -m src.web.dashboard.components.games_tab`` says which files to check when the packs did not load: its list is the loader's, so a source cannot fall out of it."""
    asked: list[str] = []

    def missing(path) -> bool:
        asked.append(Path(path).name)
        return False

    _bundle_files(monkeypatch, tmp_path, [])
    monkeypatch.setattr(games_tab, "file_exists", missing)
    games_tab.load_bundles_data()
    monkeypatch.setattr(games_tab, "file_exists", lambda path: False)  # the tab itself then finds no file at all, as on a checkout without data
    monkeypatch.setattr(games_tab, "load_all_games_data", lambda: None)

    with caplog.at_level(logging.DEBUG, logger=games_tab.__name__):  # the lines of the stand-alone app go out at DEBUG
        games_tab.build_test_app()

    (line,) = [text for text in _said(caplog) if "Check if" in text and "bundles" in text]
    assert asked == ["bundles.json", "humblebundles.json", "ggdeals_bundles.json"]  # one question per file, in the order of the loader
    assert all(name in line for name in asked)


# --- Giveaways: the ETL keeps the live ones in giveaways.json and nothing read them ---


GIVEAWAYS = [
    {"title": "Dead Age 2 on GOG", "link": "https://example.invalid/g2", "published": "2026-11-27T16:39:24.000Z", "expires": "2026-11-30T14:00:23Z"},
    {"title": "Vertical Drop Heroes HD on Fanatical", "link": "https://example.invalid/g1", "published": "2026-11-27T16:45:12.000Z", "expires": "2026-11-28T23:59:00Z"},
]


def test_giveaways_list_the_soonest_to_end_first(monkeypatch: pytest.MonkeyPatch, fresh_games_data) -> None:
    monkeypatch.setattr(games_tab, "giveaways_repo", SimpleNamespace(get=lambda: {"results": GIVEAWAYS}))

    games_tab.load_giveaways_data()

    assert _texts(games_tab.render_giveaways_sub_tab(games_tab.ALL_GAMES_DATA["giveaways"])) == [
        "Juego",
        "Vence",
        "Vertical Drop Heroes HD on Fanatical",
        "2026-11-29",  # 23:59 UTC is already the next day in Spain
        "Dead Age 2 on GOG",
        "2026-11-30",
    ]


def test_no_giveaway_is_a_quiet_state_not_an_error(monkeypatch: pytest.MonkeyPatch, fresh_games_data) -> None:
    monkeypatch.setattr(games_tab, "giveaways_repo", SimpleNamespace(get=lambda: {"results": []}))

    games_tab.load_giveaways_data()

    assert games_tab.DATA_LOADED_SUCCESSFULLY["giveaways"] is True
    assert "No hay ningún juego gratis para reclamar ahora mismo." in _texts(games_tab.render_giveaways_sub_tab(games_tab.ALL_GAMES_DATA["giveaways"]))


# --- A source that went quiet says so (the July deals shown as current for four months) ---


def _one_deal(published) -> pd.DataFrame:
    games_tab.DATA_LOADED_SUCCESSFULLY["deals"] = True
    return pd.DataFrame({"title": ["A deal"], "published_date": [published], "discount_numeric": [float("nan")]})


def test_a_source_that_went_quiet_is_said_above_the_table(fresh_games_data) -> None:
    rendered = games_tab.render_deals_sub_tab(_one_deal(pd.Timestamp("2026-07-22T04:16:43Z")), now=NOW)

    assert isinstance(rendered, list) and len(rendered) == 2
    assert "La oferta más reciente es del 2026-07-22 (hace 128 días): la fuente lleva tiempo sin novedades." in _texts(rendered[0])[0]
    assert _texts(rendered[1])[:6] == ["Título", "Tienda", "Precio nuevo", "Precio anterior", "Descuento", "Publicado"]


def test_a_live_source_gets_no_note(fresh_games_data) -> None:
    rendered = games_tab.render_deals_sub_tab(_one_deal(NOW - pd.Timedelta(days=1, hours=23)), now=NOW)

    assert not isinstance(rendered, list)


def test_nothing_is_said_without_a_dated_item(fresh_games_data) -> None:
    assert not isinstance(games_tab.render_deals_sub_tab(_one_deal(pd.NaT), now=NOW), list)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (pd.Timestamp("2026-11-26T23:30:00Z"), "2026-11-27"),
        (pd.Timestamp("2026-07-26T23:30:00Z"), "2026-07-27"),  # summer time is two hours ahead
        (pd.Timestamp("2026-11-26T12:00:00"), "2026-11-26"),  # no zone: shown as it comes
        (pd.NaT, "N/A"),
        (None, "N/A"),
    ],
)
def test_the_day_shown_is_the_one_in_spain(value, expected) -> None:
    assert games_tab.format_display_date(value) == expected


def test_the_trending_table_does_not_call_a_price_nobody_stated_free(fresh_games_data, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """T-394: a record the Itch.io ETL builds from a link alone carries no price (null). "Gratis" would be a price nobody stated."""
    rows = [
        {"title": "Priced game", "link": "https://example.invalid/p", "author": "Studio", "price": "$4.99"},
        {"title": "Free game", "link": "https://example.invalid/f", "author": "Studio", "price": "Free"},
        {"title": "Link alone", "link": "https://example.invalid/l", "author": "Unknown Author", "price": None},
    ]
    (tmp_path / "itchio_trending.json").write_text(json.dumps(rows), encoding="utf-8")
    monkeypatch.setattr(games_tab, "get_data_path", lambda domain, name: str(tmp_path / name))

    games_tab.load_trending_data()
    cells = _texts(games_tab.render_trending_sub_tab(games_tab.ALL_GAMES_DATA["trending"]))

    assert cells == ["Título", "Autor", "Precio", "Priced game", "Studio", "$4.99", "Free game", "Studio", "Gratis", "Link alone", "Unknown Author", "N/A"]


# --- The stand-alone app: python -m src.web.dashboard.components.games_tab (T-198) ---
# Its block read DATA_LOADED_SUCCESSFULLY["trending"] before that key existed (load_trending_data() adds it) and died on KeyError.


START_KEYS = ["deals", "giveaways", "bundles"]
TRENDING = [{"title": "Itch trending game", "link": "https://example.invalid/t", "author": "Studio", "price": 4.99}]


@pytest.fixture
def clean_slate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The module as a fresh import has it: nothing loaded, and "trending" in neither dict until its loader runs."""
    monkeypatch.setattr(games_tab, "ALL_GAMES_DATA", {key: pd.DataFrame() for key in START_KEYS})
    monkeypatch.setattr(games_tab, "DATA_LOADED_SUCCESSFULLY", dict.fromkeys(START_KEYS, False))


def _sources_under(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Every source reads, or misses, its file under tmp_path: never data/."""
    monkeypatch.setattr(games_tab, "get_data_path", lambda domain, name: str(tmp_path / name))
    for file_name, repo in (("deals.json", "deals_repo"), ("giveaways.json", "giveaways_repo")):
        monkeypatch.setattr(games_tab, repo, games_tab.GamesRepository(str(tmp_path / file_name)))


def _said(caplog) -> list[str]:
    """What the logger of the module wrote since the test began."""
    return [record.getMessage() for record in caplog.records if record.name == games_tab.__name__]


def test_the_standalone_app_builds_without_a_single_file(clean_slate, monkeypatch: pytest.MonkeyPatch, tmp_path, caplog) -> None:
    _sources_under(monkeypatch, tmp_path)

    with caplog.at_level(logging.DEBUG, logger=games_tab.__name__):  # the lines of the whole load and of the stand-alone app go out at DEBUG
        games_tab.load_all_games_data()
        assert _said(caplog).count("Attempted to load all games data.") == 1  # load_all_games_data logged it twice
        app = games_tab.build_test_app()

    assert isinstance(app, dash.Dash)
    assert set(games_tab.DATA_LOADED_SUCCESSFULLY) == set(KEYS)  # the loaders add "trending" to both dicts
    assert not any(games_tab.DATA_LOADED_SUCCESSFULLY.values())
    assert "Faltan todos los archivos de datos de juegos. Ejecuta los ETL correspondientes." in _texts(app.layout)
    logged = _said(caplog)
    assert "Games Test: Data for 'trending' not loaded or empty - 0 records." in logged
    assert any("Check if" in text and "itchio_trending.json" in text for text in logged)


def test_the_standalone_app_renders_every_subtab_with_its_data(clean_slate, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    _sources_under(monkeypatch, tmp_path)
    files = (("deals.json", DEALS), ("giveaways.json", GIVEAWAYS), ("bundles.json", BUNDLES), ("humblebundles.json", HUMBLE), ("itchio_trending.json", TRENDING))
    for file_name, rows in files:
        (tmp_path / file_name).write_text(json.dumps(rows), encoding="utf-8")

    app = games_tab.build_test_app()

    assert {key for key, loaded in games_tab.DATA_LOADED_SUCCESSFULLY.items() if loaded} == set(KEYS)
    texts = _texts(app.layout)
    for title in ("Cheap at 93 percent", "Dead Age 2 on GOG", "Humble choice", "Itch trending game"):
        assert title in texts


def test_the_metacritic_subtab_is_gone(clean_slate, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """T-196: its feed answers 410 Gone, so the subtab was always empty; nothing of the tab reads its file any more."""
    _sources_under(monkeypatch, tmp_path)

    app = games_tab.build_test_app()

    assert "Reviews (Metacritic)" not in _texts(app.layout)
    assert "metacritic" not in games_tab.ALL_GAMES_DATA
    assert "metacritic" not in inspect.getsource(games_tab).lower()


# --- Every file the tab names is written by an ETL of the cycle (T-437) ---
# ``new_releases`` was a key of the map of files of the tab, and no ETL wrote it: the tab asked for a file nobody
# produces. The files the tab names are walked against the ETL scripts the orchestrator runs, read as trees.


def _files_the_tab_names(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every file of ``games`` the tab looks for: what it asks ``file_exists`` about while it renders with nothing loaded, and the file of every repository it holds.

    It is what the tab looks for, not every path it builds: the render loop computes ``trending.json`` and replaces it with ``itchio_trending.json`` at once.
    """
    looked: list[str] = []
    file_exists = games_tab.file_exists

    def looking(path: str) -> bool:
        looked.append(Path(path).name)
        return file_exists(path)

    monkeypatch.setattr(games_tab, "file_exists", looking)
    games_tab.render_games_tab()
    held = (games_tab.deals_repo, games_tab.giveaways_repo, games_tab.bundles_repo, games_tab.trending_repo, *(repo for tracker in games_tab.GAME_TRACKERS.values() for repo in tracker["repos"].values()))
    return sorted({*looked, *(repo.data_path.name for repo in held)})


def _literals_a_writer_gives(tree: ast.AST) -> list[str]:
    """The string literals a script gives to a call or to a name by an assignment: ``_save(frame, "deals")``, ``OUTPUT_NAME = "ggdeals_bundles"``.

    A docstring, the key of a dict, a f-string or a comparison names no file, so none is read.
    """
    literals: list[str] = []

    def take(node: ast.AST | None) -> None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            literals.append(node.value)

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for given in (*node.args, *(keyword.value for keyword in node.keywords)):
                take(given)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            take(node.value)
    return literals


def _json_files_named(tree: ast.AST) -> set[str]:
    """The JSON files a script names through those literals: a stem (``"deals"``), a file name or a path to one."""
    files = set()
    for literal in _literals_a_writer_gives(tree):
        last = literal.replace("\\", "/").rsplit("/", 1)[-1]
        if last.endswith(".json"):
            files.add(last)
        elif re.fullmatch(r"[a-z0-9_]+", last):
            files.add(f"{last}.json")
    return files


def _names_the_games_domain(script: Path, tree: ast.AST) -> bool:
    """Whether a script writes under ``data/games``: it is one of ``src/etl/games``, or it names the domain in a literal."""
    if script.as_posix().endswith("/src/etl/games/" + script.name):
        return True
    return any(isinstance(node, ast.Constant) and isinstance(node.value, str) and (node.value == "games" or "data/games" in node.value) for node in ast.walk(tree))


def _json_files_the_cycle_writes_under_games() -> dict[str, list[str]]:
    """The JSON files of ``games`` the ETL scripts of the cycle name (see ``_json_files_named``), each with the scripts that name it."""
    import run_all_etl_orchestrator as orchestrator

    written: dict[str, list[str]] = {}
    for entry in orchestrator.ETL_SCRIPTS:
        if not entry.startswith("src/etl/"):
            continue  # the watcher of freshness runs in the cycle too, and writes no file of the tab
        script = REPO_ROOT / entry
        tree = ast.parse(script.read_text(encoding="utf-8"))
        if _names_the_games_domain(script, tree):
            for name in _json_files_named(tree):
                written.setdefault(name, []).append(script.name)
    return written


@pytest.fixture
def the_module_map(monkeypatch: pytest.MonkeyPatch) -> None:
    """The two dictionaries of the module empty, with the keys the module itself declares: a key added to it is walked, not one a hand-made list remembers."""
    keys = list(games_tab.ALL_GAMES_DATA)
    monkeypatch.setattr(games_tab, "ALL_GAMES_DATA", dict.fromkeys(keys, pd.DataFrame()))
    monkeypatch.setattr(games_tab, "DATA_LOADED_SUCCESSFULLY", dict.fromkeys(keys, False))


def test_every_file_the_tab_names_is_written_by_an_etl_of_the_cycle(the_module_map, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """The tab names a file, and an ETL the orchestrator runs names it too: a file nobody writes can never be shown."""
    _sources_under(monkeypatch, tmp_path)
    _no_tracker_file(monkeypatch)
    named = _files_the_tab_names(monkeypatch)
    written = _json_files_the_cycle_writes_under_games()

    assert {"deals.json", "giveaways.json", "bundles.json", "humblebundles.json", "ggdeals_bundles.json", "itchio_trending.json", "eshop_jp_deals.json", "key_shop_deals.json", "gift_card_deals.json"} <= set(named)  # the walk sees the sources and the trackers
    orphans = sorted(name for name in named if name not in written)
    assert orphans == [], f"the tab names a file that no ETL of the cycle writes: {orphans}"


def test_the_registry_of_games_names_no_new_releases() -> None:
    """The other place that named it: the registry of games held a repository on a file that no ETL writes."""
    from src.repositories import repository_manager

    assert "new_releases" not in repository_manager.create_games_repository_manager().get_available_repositories()


def test_the_walk_reads_what_a_writer_names_and_nothing_else() -> None:
    """A stem, a file name and a path count when they are given to a call or to a name; a docstring, a key, an f-string or a comparison do not."""
    source = '''
"""
deals.json in a docstring names nothing.
"""
OUTPUT_NAME = "ggdeals_bundles"
path = os.path.join(folder, "humblebundles.json")
save(frame, "deals")
save(frame, "data/games/key_shop_deals.json")
report = {"bundles": [], "bundles.json": 1}
if name == "itchio_trending":
    logger.info(f"saved {name}_deals.json")
'''
    assert _json_files_named(ast.parse(source)) == {"ggdeals_bundles.json", "humblebundles.json", "deals.json", "key_shop_deals.json"}


# --- The tab's chrome is Spanish (T-248) ---
SPANISH_BAR = ["💰 Ofertas", "🎁 Juegos gratis", "📦 Packs", "🔥 Tendencias de Itch.io", "Nintendo eShop JP", "Tiendas de claves", "Tarjetas regalo"]
ENGLISH_CELLS = ("Title", "Store", "New Price", "Old Price", "Published", "Games Count", "Expiry Date", "Game", "Expires", "Author", "Price", "Free", "Loading…")


def _no_tracker_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """No file of a tracker: a source without its key writes none, and nothing of them is looked up under data/."""
    for tracker in games_tab.GAME_TRACKERS.values():
        for repo in tracker["repos"].values():
            monkeypatch.setattr(repo, "is_available", lambda: False)


def _subtab_labels(layout) -> list[str]:
    bar = next(node for node in _nodes(layout) if getattr(node, "id", None) == "games-sub-tabs")
    return [tab.label for tab in bar.children]


def _nodes(node):
    yield node
    children = getattr(node, "children", None)
    for child in children if isinstance(children, (list, tuple)) else []:
        yield from _nodes(child)


def _every_source_under(tmp_path, trending=TRENDING) -> None:
    files = (("deals.json", DEALS), ("giveaways.json", GIVEAWAYS), ("bundles.json", BUNDLES), ("humblebundles.json", HUMBLE), ("itchio_trending.json", trending))
    for file_name, rows in files:
        (tmp_path / file_name).write_text(json.dumps(rows), encoding="utf-8")


def test_the_subtab_bar_and_every_table_speak_spanish(clean_slate, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """A name that is a source's proper name stays (Nintendo eShop JP, Itch.io); a common noun is translated."""
    _sources_under(monkeypatch, tmp_path)
    _no_tracker_file(monkeypatch)
    _every_source_under(tmp_path, TRENDING + [{"title": "A free game", "link": "https://example.invalid/f", "author": "Studio", "price": 0}])
    games_tab.load_all_games_data()

    layout = games_tab.render_games_tab()
    texts = _texts(layout)

    assert _subtab_labels(layout) == SPANISH_BAR
    assert [node.children for node in _nodes(layout) if isinstance(node, html.H3)] == ["Games"]  # the main tab's name, the one the user chose
    for spanish in ("Título", "Tienda", "Precio nuevo", "Precio anterior", "Descuento", "Publicado", "Precio", "Nº de juegos", "Caduca", "Juego", "Vence", "Autor", "Gratis"):
        assert spanish in texts, spanish
    assert not [text for text in texts if text in ENGLISH_CELLS]


def test_what_the_tab_says_without_data_is_spanish(clean_slate, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    _sources_under(monkeypatch, tmp_path)
    _no_tracker_file(monkeypatch)
    games_tab.load_all_games_data()
    assert "Faltan todos los archivos de datos de juegos. Ejecuta los ETL correspondientes." in _texts(games_tab.render_games_tab())  # not one file

    (tmp_path / "deals.json").write_text("{not json", encoding="utf-8")  # a file is there and nothing could be read
    games_tab.load_all_games_data()
    rendered = games_tab.render_games_tab()
    assert "No se pudieron cargar los datos de juegos o no hay datos. Revisa la consola para más detalles." in _texts(rendered)
    assert not [node for node in _nodes(rendered) if getattr(node, "id", None) == "games-sub-tabs"]  # nothing to show: no bar

    (tmp_path / "giveaways.json").write_text("[]", encoding="utf-8")  # an empty giveaway file is a quiet state, not an error
    games_tab.load_all_games_data()
    texts = _texts(games_tab.render_games_tab())
    assert "Sin datos de ofertas todavía o no se pudieron cargar." in texts
    assert "No hay ningún juego gratis para reclamar ahora mismo." in texts
    assert "Sin datos de packs todavía o no se pudieron cargar." in texts
    assert "Sin datos de tendencias de Itch.io todavía o no se pudieron cargar." in texts
    assert "No se pudieron cargar los datos de juegos o no hay datos" not in texts


def test_a_bundle_source_that_went_quiet_is_said_above_the_table_in_spanish(fresh_games_data) -> None:
    games_tab.DATA_LOADED_SUCCESSFULLY["bundles"] = True
    frame = pd.DataFrame({"title": ["A bundle"], "published_date": [pd.Timestamp("2026-07-22T04:16:43Z")], "currency": ["EUR"], "game_count_numeric": [1], "expiry_date": [pd.NaT], "price_numeric": [1.0]})

    rendered = games_tab.render_bundles_sub_tab(frame, now=NOW)

    assert "El pack más reciente es del 2026-07-22 (hace 128 días): la fuente lleva tiempo sin novedades." in _texts(rendered[0])[0]
    two_days = games_tab.render_deals_sub_tab(_one_deal(NOW - pd.Timedelta(days=2)), now=NOW)
    assert "La oferta más reciente es del 2026-11-25 (hace 2 días): la fuente lleva tiempo sin novedades." in _texts(two_days[0])[0]


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("Spain", "España"),
        ("Europe", "Europa"),
        ("Global", "Mundo"),
        ("Rest of world", "Resto del mundo"),
        ("United States", "Estados Unidos"),
        ("United Kingdom", "Reino Unido"),
        ("Atlantis", "Atlantis"),  # a region the table does not know: the source's own words
        (None, "N/A"),
    ],
)
def test_the_region_column_speaks_spanish(value, shown) -> None:
    """T-297: the ETLs keep the region in English (games_tracker_common.py); the gift cards and the key shops showed it as such."""
    assert _texts(games_tab._tracker_cell({"region": value}, "region")) == [shown]
