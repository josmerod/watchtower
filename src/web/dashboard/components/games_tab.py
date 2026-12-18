import io
import json
import os
import re  # For parsing prices
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import dash
import dash_bootstrap_components as dbc
import pandas as pd
from dash import Input, Output, State, dcc, html

from src.exceptions.base import error_text

# Import repository pattern (NEW)
from src.repositories import BaseRepository
from src.utils.datetime_utils import in_utc
from src.utils.logging import get_logger
from src.web.dashboard.components.shared.cache import read_text  # the text of a data file, through the cache of the process (T-180)
from src.web.dashboard.components.shared.loading import loading_zone

# Import shared utilities
from src.web.dashboard.utils import DROPDOWN_LABELS, cell, file_exists, get_data_path, parse_date_universal

logger = get_logger(__name__)

# --- Constants ---
DATA_BASE_PATH = get_data_path("games", "")  # Relative to this file


# NEW: Repository-based loading (SOLID Pattern)
class GamesRepository(BaseRepository[dict[str, Any]]):
    """Repository for games data."""

    def __init__(self, data_path: str):
        """Initialize games repository.

        Args:
            data_path: Path to games data file
        """
        super().__init__(
            data_path=Path(data_path),
            cache_ttl_seconds=3600,  # 1 hour cache
            enable_cache=True,
        )

    def transform_data(self, raw_data: Any) -> dict[str, Any]:
        """Transform JSON data into games data structure.

        Args:
            raw_data: Raw JSON data

        Returns:
            Games data dictionary
        """
        if isinstance(raw_data, dict):
            return raw_data
        elif isinstance(raw_data, list):
            return {"results": raw_data}
        else:
            return {}


# Deals and giveaways are read through a repository; bundles and itch.io trending read their files directly
deals_repo = GamesRepository(get_data_path("games", "deals.json"))
giveaways_repo = GamesRepository(get_data_path("games", "giveaways.json"))
ALL_GAMES_DATA = {
    "deals": pd.DataFrame(),
    "giveaways": pd.DataFrame(),
    "bundles": pd.DataFrame(),
}
DATA_LOADED_SUCCESSFULLY = dict.fromkeys(ALL_GAMES_DATA, False)

# --- Price trackers (T-139, T-140 and T-225) ---
# Three subtabs that read nothing when the tab opens: each is a shell with its filters, and its controller
# (register_games_callbacks) builds its table when the subtab is opened or a filter changes. Their state is not
# in ALL_GAMES_DATA: that holds the subtabs the tab renders eagerly.
#
# ``default_discount`` is where the minimum-discount filter of a subtab starts ("very much reduced"), and
# ``default_region`` where the region filter of a subtab that has one starts. They live in the layout alone: no
# callback writes the value of a filter, so a filter keeps whatever the user, or a saved preset, last put in it,
# and a reload starts again at the default. A default discount is one of ``_TRACKER_DISCOUNTS``.
#
# No table shows a "historic low" or "lowest price seen" label, next to a price or anywhere else: this
# repository keeps no price history of its own, and a flag a source states (Fanatical's "best-ever",
# IsThereAnyDeal's "at its lowest price ever") is left out of the records rather than repeated.
TRACKER_ROWS = 100  # the best discounts first
_RATE_PUBLISHERS = {"ecb": "BCE"}  # as the note of the eShop JP subtab names the publisher of the rate, in Spanish


def _spanish_number(amount: float, decimals: int = 2) -> str:
    """A number the Spanish way: "1.234,57", a dot every three digits and a comma before the decimals."""
    return f"{amount:,.{decimals}f}".replace(",", " ").replace(".", ",").replace(" ", ".")


def _frame_value(frame: pd.DataFrame, column: str) -> Any:
    """The first value of a column; None when the frame has no such column or nothing in its first row."""
    if column not in frame.columns or frame.empty:
        return None
    value = frame[column].iloc[0]
    return None if pd.isna(value) else value


def _eshop_note(frame: pd.DataFrame) -> str:
    """The note of the eShop JP subtab: the yen as the store lists them, and the rate the euros beside them come from.

    A file written before a rate was ever read, or while the rate API was down with none kept, holds yen only.
    """
    text = "Precios en yenes (¥) tal como los lista la tienda japonesa"
    rate, day = _frame_value(frame, "fx_rate"), _frame_value(frame, "fx_rate_date")
    if rate and day:
        source = _frame_value(frame, "fx_rate_source")
        # A publisher the tab does not know is still named, by its id; a file that names none gets no "del …"
        publisher = _RATE_PUBLISHERS.get(source, str(source).strip().capitalize()) if source else ""
        text += f", y en euros al tipo de referencia {f'del {publisher} ' if publisher else ''}del {day} (1 € = {_spanish_number(1 / float(rate))} ¥, Frankfurter)"
    return text + ". Una oferta termina a medianoche en Japón."


# How the note of the Tiendas de claves subtab names the sources whose records are on screen, by the deal type each
# source writes. A source that needs a key the user has not set writes no file, so it is absent from the records.
_KEY_SHOP_SOURCES = {"daily_deal": "Instant Gaming (la selección del día)", "trending_deal": "Fanatical (las ofertas en tendencia)", "best_price": "las tiendas que compara IsThereAnyDeal"}
_ITAD_URL = "https://isthereanydeal.com"

# GG.deals asks for the credit, with a link to its site, wherever its bundles are shown (T-405): one line under the
# table of the Packs, and only while one of its bundles is on it. The file of its ETL names the store in every record.
_GGDEALS_STORE = "GG.deals"
_GGDEALS_URL = "https://gg.deals/"
# The variable of the environment its ETL reads the key from (``ENV_KEY`` of games_get_ggdeals_bundles.py). Without the key the
# ETL writes no file, so the tab does not warn that the file is not there (T-478). The dashboard imports no ETL, so the name is
# kept here; a test pins the two together.
GGDEALS_ENV_KEY = "GGDEALS_API_KEY"

# A file that needs a key and that nothing renews any more (T-394). Fanatical and IsThereAnyDeal write their file
# only with a key the user opts into. The day the key is gone the file stays where it is (nothing deletes data) and
# nothing rewrites it: its items were last seen by the last run that had the key. The table shows the deals of now,
# so a file whose newest item is this many hours old or more is left out of the merge, and the subtab says so in a
# line. The number is the one at which the freshness watcher calls a file of key-shop deals stale (``warn_hours`` of
# its entry for games/key_shop_deals.json: a run comes every two hours, and a day has passed at 26). The dashboard
# imports no watcher, so the constant is kept here; a test pins the two together.
KEYED_FILE_STALE_AFTER_HOURS = 26
# How that line names such a file: by its source, the way the note of the subtab does
_KEYED_FILE_SOURCES = {"fanatical_deals.json": "Fanatical", "isthereanydeal_deals.json": "IsThereAnyDeal"}


def _utc_now() -> pd.Timestamp:
    """The clock a tracker subtab reads; a test sets it, so that none depends on the day it runs."""
    return pd.Timestamp.now(tz="UTC")


def _key_shops_note(frame: pd.DataFrame) -> list[Any]:
    """The note of the Tiendas de claves subtab: which sources are on screen, and which ones appear only with a key.

    The sentence names the sources found in the records, so it never promises a shop whose file is not there.
    """
    kinds = set(frame["deal_type"].dropna().astype(str)) if "deal_type" in frame.columns else set()
    on_screen = [text for kind, text in _KEY_SHOP_SOURCES.items() if kind in kinds]
    children: list[Any] = [f"En pantalla: {', '.join(on_screen)}. "] if on_screen else []
    children.append("El descuento se calcula a partir del precio normal y el de oferta. ")
    children.append("Instant Gaming no necesita clave; Fanatical e IsThereAnyDeal aparecen cuando se configuran sus claves.")
    if "best_price" in kinds:
        children += [" Precios comparados por ", html.A("IsThereAnyDeal", href=_ITAD_URL, target="_blank"), "."]  # its terms ask for the credit
    return children


# ``name`` is what a message calls a tracker when its data could not be read, ``what`` what its counts line counts,
# and ``columns`` the headers of its table: the tab's words, in Spanish. ``default_discount`` and ``default_region``
# are documented above.
GAME_TRACKERS: dict[str, dict[str, Any]] = {
    "eshop_jp": {
        "file": "eshop_jp_deals.json",
        "name": "eShop JP",
        "what": "títulos en oferta",
        "empty": "Ningún título está en oferta ahora mismo en la eShop japonesa.",
        "default_discount": 50,
        "note": _eshop_note,  # a function of the frame: the rate and its day are in the records
        "columns": (("title", "Título"), ("platform", "Plataforma"), ("base_price", "Precio base"), ("sale_price", "Precio de oferta"), ("discount_pct", "Descuento"), ("sale_end", "Termina")),
    },
    "key_shops": {
        "file": "key_shop_deals.json",
        "more_files": ("fanatical_deals.json", "isthereanydeal_deals.json"),  # one file per source that needs a key: there only once the user opts in, and left out once nothing renews it
        "name": "tiendas de claves",
        "what": "ofertas",
        "empty": "Ninguna tienda de claves tiene ofertas ahora mismo.",
        "default_discount": 70,
        "note": _key_shops_note,  # a function of the frame: which sources are in the records
        # ``shop`` is the key shop that sells, ``store`` the store the key is redeemed on (Steam, EA App): two names
        # so the two columns do not read alike
        "columns": (
            ("title", "Título"),
            ("shop", "Tienda"),
            ("platform", "Plataforma"),
            ("store", "Canjear en"),
            ("region", "Región"),
            ("base_price", "Precio base"),
            ("sale_price", "Precio de oferta"),
            ("discount_pct", "Descuento"),
            ("sale_end", "Termina"),
        ),
    },
    "gift_cards": {
        "file": "gift_card_deals.json",
        "name": "tarjetas regalo",
        "what": "tarjetas regalo por debajo de su valor facial",
        "empty": "Ninguna tarjeta regalo está por debajo de su valor facial ahora mismo.",
        "default_discount": 10,
        "regions": (("España", "spain"), ("Europa", "europe")),  # its region filter offers these two and every region
        "default_region": "spain",
        "note": "El precio base de una tarjeta regalo es lo que vale. Comprueba que la región de la tarjeta sea la de tu cuenta antes de comprarla.",
        "columns": (("title", "Tarjeta"), ("shop", "Tienda"), ("platform", "Plataforma"), ("region", "Región"), ("base_price", "Valor facial"), ("sale_price", "Precio"), ("discount_pct", "Descuento")),
    },
}
for _key, _tracker in GAME_TRACKERS.items():
    # A repository on each file the tracker reads: the first is the one its ETL writes, the others are there only
    # when the user opts into the key of their source. The table merges them all while their items are recent.
    _tracker["repos"] = {name: GamesRepository(get_data_path("games", name)) for name in (_tracker["file"], *_tracker.get("more_files", ()))}
    _tracker["tab_id"] = f"subtab-{_key.replace('_', '-')}"


# --- Price Parsing Utility ---
def parse_price(price_str):
    if pd.isna(price_str) or price_str is None or str(price_str).strip() == "":
        return 0.0
    if isinstance(price_str, (int, float)):  # Already a number
        return float(price_str)

    s_price = str(price_str).strip().lower()
    if s_price == "free" or "gratis" in s_price:
        return 0.0

    # Remove currency symbols and other non-numeric characters (except decimal point)
    # Handles formats like "$19.99", "€19,99", "19.99 USD"
    cleaned_price = re.sub(r"[^\d\.,]", "", s_price)

    # Standardize decimal separator to '.'
    if "," in cleaned_price and "." in cleaned_price:  # e.g. 1.234,56
        cleaned_price = cleaned_price.replace(".", "")  # Remove thousand separator
        cleaned_price = cleaned_price.replace(",", ".")
    elif "," in cleaned_price:  # e.g. 1234,56 or 1,23 (treat as decimal if only one)
        # Heuristic: if it's a single comma, assume it's decimal
        if cleaned_price.count(",") == 1 and len(cleaned_price.split(",")[-1]) == 2:
            cleaned_price = cleaned_price.replace(",", ".")
        else:  # Multiple commas or not a typical decimal format, remove them
            cleaned_price = cleaned_price.replace(",", "")

    try:
        return float(cleaned_price)
    except ValueError:
        # Return 0.0 for invalid prices instead of None
        return 0.0


def _is_a_list_of_records(rows: Any) -> bool:
    """Whether ``rows`` is what every ETL of the tab writes: a JSON array of records (``to_json(orient="records")``), ``[]`` when a run found nothing.

    An object, a list of scalars or a list of empty things is not it. pandas made a table of the first two without a
    word, and called the third an empty file (T-436).
    """
    return isinstance(rows, list) and all(isinstance(row, dict) for row in rows) and (not rows or any(rows))


# --- Data Loading Functions (using repositories) ---


def load_deals_data():
    """Load deals data using repository pattern (NEW)."""
    global ALL_GAMES_DATA, DATA_LOADED_SUCCESSFULLY

    try:
        data = deals_repo.get()

        if not data:
            ALL_GAMES_DATA["deals"] = pd.DataFrame()
            DATA_LOADED_SUCCESSFULLY["deals"] = False
            return

        # games_get_deals.py writes an array of records; the repository hands it back as {"results": [...]}
        rows = data.get("results") if isinstance(data, dict) else data
        if not _is_a_list_of_records(rows):
            logger.error("Error (Deals): deals.json is not a list of records as games_get_deals.py writes it; nothing was loaded from it.")
            ALL_GAMES_DATA["deals"] = pd.DataFrame()
            DATA_LOADED_SUCCESSFULLY["deals"] = False
            return

        # Convert to DataFrame
        if isinstance(data, dict):
            df = pd.json_normalize(data, "results")
        else:
            df = pd.DataFrame(rows)

        if df.empty:
            ALL_GAMES_DATA["deals"] = pd.DataFrame()
            DATA_LOADED_SUCCESSFULLY["deals"] = True
            return

        # Standardize columns to the names the table uses. games_get_deals.py writes title, link, store, price
        # (the current lowest price), discount ("-93%") and published; nothing writes the camel-case names (T-155).
        df.rename(
            columns={
                "url": "link",
                "newPrice": "price_new",
                "price": "price_new",
                "oldPrice": "price_old",
                "addedDate": "published_date_str",
                "published": "published_date_str",
                "name": "title",
            },
            inplace=True,
        )

        # Ensure essential columns exist
        expected_cols = [
            "title",
            "link",
            "store",
            "price_new",
            "price_old",
            "discount",
            "published_date_str",
        ]
        for col in expected_cols:
            if col not in df.columns:
                df[col] = None

        # IsThereAnyDeal serves the ES/EUR feeds. A file from before the ETL wrote the currency holds euros as well.
        if "currency" not in df.columns:
            df["currency"] = "EUR"

        df["published_date"] = df["published_date_str"].apply(lambda x: parse_date_universal(x, "Games"))
        df["price_new_numeric"] = df["price_new"].apply(parse_price)

        if "discount" in df.columns:
            df["discount_numeric"] = df["discount"].astype(str).str.extract(r"(\d+)").astype(float)
        else:
            df["discount_numeric"] = None

        # No source gives the old price: the current one and the discount tell it (0.47 at -93% was 6.71).
        # Without a usable discount it stays NaN, which the table shows as N/A.
        df["price_old_numeric"] = (df["price_new_numeric"] / (1 - df["discount_numeric"] / 100)).where(df["discount_numeric"].between(1, 99) & df["price_new_numeric"].gt(0))

        df = df.sort_values(by="published_date", ascending=False, na_position="last")

        ALL_GAMES_DATA["deals"] = df
        DATA_LOADED_SUCCESSFULLY["deals"] = True
        logger.info(f"Info (Deals): Loaded {len(df)} deals.")

    except Exception as e:
        logger.error(f"Error (Deals): {error_text(e)}")
        ALL_GAMES_DATA["deals"] = pd.DataFrame()
        DATA_LOADED_SUCCESSFULLY["deals"] = False


def load_bundles_data():
    global ALL_GAMES_DATA, DATA_LOADED_SUCCESSFULLY
    # (file, store when the file states none, currency of its prices when the file states none, the variable of the environment its ETL needs a key in)
    file_paths_with_store = [
        (
            get_data_path("games", "bundles.json"),
            "Varios",  # Default store if not specified in data: the tab's word, so it is Spanish
            "EUR",  # IsThereAnyDeal serves the ES/EUR feed
            None,
        ),
        (get_data_path("games", "humblebundles.json"), "Humble Bundle", "USD", None),
        (get_data_path("games", "ggdeals_bundles.json"), "GG.deals", "EUR", GGDEALS_ENV_KEY),  # there only with GGDEALS_API_KEY (T-405); the file states both in every record
    ]

    all_bundles_dfs = []
    any_file_processed_successfully = False

    for file_path, store_name_default, currency_default, key in file_paths_with_store:
        if not file_exists(file_path):
            if key and not os.getenv(key):
                # The ETL of a file that needs a key writes none while the key is not set (T-478): the file is not missing. Said at DEBUG, and not as a
                # warning: a reader of the log counts the lines that begin with "Warning", and this one is no loss.
                logger.debug(f"Bundles: no file at {file_path}: its ETL writes one only with a key in {key}, and none is set.")
            else:
                logger.warning(f"Warning (Bundles): File not found at {file_path}")
            continue  # Skip this file

        try:
            # The text is read once, through the cache of the dashboard: its shape is looked at before pandas makes a table of it, and pandas converts it as it always did
            text = read_text(file_path)
            if not _is_a_list_of_records(json.loads(text)):  # a text that is not JSON raises here, and the handler below says so
                logger.error(f"Error (Bundles): {file_path} is not a list of records as its ETL writes it; nothing was loaded from it.")
                continue
            df = pd.read_json(io.StringIO(text))
            if df.empty:
                logger.info(f"Info (Bundles): File {file_path} was empty.")
                any_file_processed_successfully = True  # File existed and was valid
                continue

            # Standardize columns - adjust based on actual keys
            # bundles.json: title, link, published, price, games. humblebundles.json: title, link, end_date, price, games.
            # ggdeals_bundles.json: all of those and store, currency, items_count (T-405).
            df.rename(
                columns={
                    "url": "link",
                    "endDate": "expiry_date_str",
                    "expiryDate": "expiry_date_str",  # another common name
                    "end_date": "expiry_date_str",
                    "published": "published_date_str",
                    "name": "title",
                    "humbleLink": "link",  # Specific to humblebundles.json
                    "humbleTitle": "title",  # Specific to humblebundles.json
                },
                inplace=True,
            )

            # Add store if not present
            if "store" not in df.columns:
                df["store"] = store_name_default
            else:  # Fill NaN stores with default if column exists but value is missing
                df["store"] = df["store"].fillna(store_name_default)

            if "currency" not in df.columns:
                df["currency"] = currency_default

            # Ensure essential columns
            expected_cols = [
                "title",
                "link",
                "store",
                "price",
                "game_count",
                "expiry_date_str",
                "published_date_str",
            ]
            for col in expected_cols:
                if col not in df.columns:
                    df[col] = None  # Add missing columns with None

            # Both sources list the games of a bundle instead of counting them, and Humble lists only the first
            # eleven: its own count (items_count) is the one to show, the length of the list is the fallback.
            counted = df["items_count"] if "items_count" in df.columns else pd.Series(None, index=df.index, dtype="object")
            listed = df["games"].apply(lambda games: len(games) if isinstance(games, (list, tuple)) else None) if "games" in df.columns else pd.Series(None, index=df.index, dtype="object")
            df["game_count"] = counted.where(pd.to_numeric(counted, errors="coerce").notna(), listed)

            df["expiry_date"] = df["expiry_date_str"].apply(lambda x: parse_date_universal(x, "Games"))
            price_numeric = df["price"].apply(parse_price)
            # "Pay what you want" and "Free" state no amount: price_numeric stays empty and the table shows the words
            df["price_numeric"] = price_numeric.where(price_numeric.gt(0) | df["price"].astype(str).str.contains(r"\d"))

            # 'game_count' might need extraction if it's like "10 games"
            if "game_count" in df.columns and df["game_count"].dtype == "object":
                df["game_count_numeric"] = df["game_count"].astype(str).str.extract(r"(\d+)").astype(float).fillna(0).astype(int)
            elif "game_count" in df.columns:  # Already numeric
                df["game_count_numeric"] = pd.to_numeric(df["game_count"], errors="coerce").fillna(0).astype(int)
            else:
                df["game_count_numeric"] = 0

            all_bundles_dfs.append(df)
            any_file_processed_successfully = True
            logger.info(f"Info (Bundles): Loaded {len(df)} bundles from {os.path.basename(file_path)}.")

        except ValueError as e:
            logger.error(f"Error (Bundles): Could not decode JSON from {file_path}. Error: {error_text(e)}")
        except Exception as e:
            logger.error(f"Error (Bundles): Failed to read or process {file_path}. Error: {error_text(e)}")

    if not all_bundles_dfs:
        ALL_GAMES_DATA["bundles"] = pd.DataFrame()
        # If any file was processed (even if empty), consider it a "successful" load attempt for this category
        DATA_LOADED_SUCCESSFULLY["bundles"] = any_file_processed_successfully
        if not any_file_processed_successfully:
            logger.warning("Warning (Bundles): No bundle files found or processed.")
        return

    # Filter out empty DataFrames to avoid FutureWarning
    non_empty_dfs = [df for df in all_bundles_dfs if not df.empty]
    if non_empty_dfs:
        # Ensure all DataFrames have consistent columns to avoid FutureWarning
        if len(non_empty_dfs) > 1:
            # Get all unique columns
            all_columns = set()
            for df in non_empty_dfs:
                all_columns.update(df.columns)

            # Add missing columns with None values
            for i, df in enumerate(non_empty_dfs):
                for col in all_columns:
                    if col not in df.columns:
                        non_empty_dfs[i] = df.assign(**{col: None})

        combined_df = pd.concat(non_empty_dfs, ignore_index=True)
    else:
        combined_df = pd.DataFrame()  # Return empty DataFrame if no data

    # Newest first on one timeline: by expiry date where the source gives one (Humble), else by publication date.
    if not combined_df.empty:
        published = pd.to_datetime(combined_df["published_date_str"].apply(lambda x: parse_date_universal(x, "Games")), errors="coerce", utc=True)
        expiry = pd.to_datetime(combined_df["expiry_date"], errors="coerce", utc=True)
        combined_df["published_date"] = published
        combined_df = combined_df.assign(sort_date=expiry.fillna(published))
        combined_df = combined_df.sort_values(by="sort_date", ascending=False, na_position="last")

    ALL_GAMES_DATA["bundles"] = combined_df
    DATA_LOADED_SUCCESSFULLY["bundles"] = True
    logger.info(f"Info (Bundles): Combined total of {len(combined_df)} bundles.")


def load_trending_data():
    global ALL_GAMES_DATA, DATA_LOADED_SUCCESSFULLY
    file_path = get_data_path("games", "itchio_trending.json")

    if not file_exists(file_path):
        logger.warning(f"Warning (Trending): File not found at {file_path}")
        ALL_GAMES_DATA["trending"] = pd.DataFrame()
        DATA_LOADED_SUCCESSFULLY["trending"] = False
        return

    try:
        # As in the loader of the packs: the text is read once through the cache, its shape is looked at first, and pandas converts it as it always did
        text = read_text(file_path)
        if not _is_a_list_of_records(json.loads(text)):  # a text that is not JSON raises here, and the handler below says so
            logger.error(f"Error (Trending): {file_path} is not a list of records as games_get_itchio_trending.py writes it; nothing was loaded from it.")
            ALL_GAMES_DATA["trending"] = pd.DataFrame()
            DATA_LOADED_SUCCESSFULLY["trending"] = False
            return
        df = pd.read_json(io.StringIO(text))
    except ValueError as e:
        logger.error(f"Error (Trending): Could not decode JSON from {file_path}. Error: {error_text(e)}")
        ALL_GAMES_DATA["trending"] = pd.DataFrame()
        DATA_LOADED_SUCCESSFULLY["trending"] = False
        return
    except Exception as e:
        logger.error(f"Error (Trending): Failed to read or process {file_path}. Error: {error_text(e)}")
        ALL_GAMES_DATA["trending"] = pd.DataFrame()
        DATA_LOADED_SUCCESSFULLY["trending"] = False
        return

    if df.empty:
        ALL_GAMES_DATA["trending"] = pd.DataFrame()
        DATA_LOADED_SUCCESSFULLY["trending"] = True  # File existed, valid, but empty
        logger.info("Info (Trending): itchio_trending.json was empty.")
        return

    # Standardize columns: 'title', 'link', 'author', 'price', 'published_date' (if available)
    # Itch.io data might have 'name' for title, 'user.name' for author, 'price_value', 'url'
    df.rename(
        columns={
            "name": "title",
            "url": "link",
            "user.name": "author",  # If author is nested
            "price_value": "price",  # If price is 'price_value'
            # 'published_at' or similar for date, if available
        },
        inplace=True,
    )

    # If author is in a nested 'user' dict and not flattened by pd.read_json's normalize
    if "user" in df.columns and isinstance(df["user"].iloc[0], dict) and "author" not in df.columns:
        df["author"] = df["user"].apply(lambda x: x.get("name") if isinstance(x, dict) else None)

    expected_cols = [
        "title",
        "link",
        "author",
        "price",
    ]  # 'published_date' might not exist for trending
    for col in expected_cols:
        if col not in df.columns:
            df[col] = None

    df["price_numeric"] = df["price"].apply(parse_price)

    # Itch.io trending might not have a reliable "published_date" for the game itself,
    # it's more about current popularity. If there's a 'crawled_date' or similar,
    # it could be used, but it's not the game's release/publish date.
    # For now, we won't sort by date unless a suitable field is identified.
    # If sorting is desired, one might sort by rank if available, or just display as is.

    ALL_GAMES_DATA["trending"] = df
    DATA_LOADED_SUCCESSFULLY["trending"] = True
    logger.info(f"Info (Trending): Loaded {len(df)} trending Itch.io games.")


def load_giveaways_data():
    """Load the live giveaways games_get_deals.py keeps in giveaways.json: title, link, published, expires."""
    global ALL_GAMES_DATA, DATA_LOADED_SUCCESSFULLY

    try:
        data = giveaways_repo.get()
        rows = data.get("results") if isinstance(data, dict) else data
        if rows is None and not data:
            rows = []  # the repository hands back {} for a file that holds nothing: the empty file
        if not _is_a_list_of_records(rows):
            logger.error("Error (Giveaways): giveaways.json is not a list of records as games_get_deals.py writes it; nothing was loaded from it.")
            ALL_GAMES_DATA["giveaways"] = pd.DataFrame()
            DATA_LOADED_SUCCESSFULLY["giveaways"] = False
            return
        if isinstance(data, dict) and "results" in data:
            df = pd.json_normalize(data, "results")
        else:
            df = pd.DataFrame(rows)

        for col in ("title", "link", "expires"):
            if col not in df.columns:
                df[col] = None
        if not df.empty:
            # Soonest first: a giveaway lasts hours or days
            df["expiry_date"] = pd.to_datetime(df["expires"].apply(lambda x: parse_date_universal(x, "Games")), errors="coerce", utc=True)
            df = df.sort_values(by="expiry_date", ascending=True, na_position="last")

        ALL_GAMES_DATA["giveaways"] = df
        DATA_LOADED_SUCCESSFULLY["giveaways"] = True
        logger.info(f"Info (Giveaways): Loaded {len(df)} giveaways.")

    except Exception as e:
        logger.error(f"Error (Giveaways): {error_text(e)}")
        ALL_GAMES_DATA["giveaways"] = pd.DataFrame()
        DATA_LOADED_SUCCESSFULLY["giveaways"] = False


def load_all_games_data():
    # This will call the individual loaders
    load_deals_data()
    load_giveaways_data()
    load_bundles_data()
    load_trending_data()
    # GiantBomb games/reviews removed
    logger.debug("Attempted to load all games data.")


# Load data dynamically instead of at import time
# load_all_games_data()


# --- Layout Rendering Functions ---
_SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£", "JPY": "¥"}
_TRACKER_DISCOUNTS = (10, 25, 50, 70, 75, 90)  # the steps of the minimum-discount filter; every default is one of them
_ALL_REGIONS = "all"  # the value of "Todas las regiones" in a region filter


def _symbol(currency) -> str:
    """The sign of a currency code; euros when none is given, the currency of the feeds this tab reads."""
    if currency is None or (not isinstance(currency, str) and pd.isna(currency)):
        return "€"
    return _SYMBOLS.get(currency, "€")


def _money(amount, currency=None) -> str:
    """An amount with the sign of its currency ("€9.71"), or N/A when there is no amount."""
    if amount is None or pd.isna(amount):
        return "N/A"
    return f"{_symbol(currency)}{amount:.2f}"


def _tracker_money(amount, currency=None) -> str:
    """A price of a tracker: whole yen ("¥1,230"), two decimals in every other currency ("€45.39")."""
    if amount is None or pd.isna(amount):
        return "N/A"
    if currency == "JPY":
        return f"{_SYMBOLS['JPY']}{int(amount):,}"
    return _money(amount, currency)


def format_display_date(dt_obj):
    if pd.isna(dt_obj) or dt_obj is None:
        return "N/A"
    # The dates come in UTC, with their zone or without it (T-409); the day to show is the one in Spain
    return in_utc(dt_obj).astimezone(ZoneInfo("Europe/Madrid")).strftime("%Y-%m-%d")  # Simpler date format for tables


def _bundle_price(row) -> str:
    """An amount in the currency of its source, the words of the source when it states none ("Pay what you want"), else N/A."""
    if pd.notna(row.get("price_numeric")):
        return _money(row["price_numeric"], row.get("currency"))
    words = str(row.get("price") or "").strip()
    return words if words and words.lower() not in {"none", "nan", "n/a"} else "N/A"


def _ggdeals_credit(shown: pd.DataFrame) -> html.P | None:
    """«Datos de packs de GG.deals», the name a link that opens the site in a tab of its own; None while none of its bundles is on the table."""
    if "store" not in shown.columns or not shown["store"].eq(_GGDEALS_STORE).any():
        return None
    return html.P(["Datos de packs de ", html.A(_GGDEALS_STORE, href=_GGDEALS_URL, target="_blank", rel="noopener")], className="text-muted small mt-2 mb-0")


def _quiet_source_note(frame, date_col: str, subject: str, now=None):
    """A line for above a table when the source's newest item is two days old or more.

    The deals of July 2026 were shown as current for four months: every row carried its own date, nothing said
    that the source had gone quiet. ``None`` while the newest item is recent or no item is dated.
    ``subject`` names the newest item in Spanish, with its article ("El pack más reciente").
    """
    if frame.empty or date_col not in frame.columns:
        return None
    newest = pd.to_datetime(frame[date_col], errors="coerce", utc=True).max()
    if pd.isna(newest):
        return None
    age_days = ((pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)) - newest).days
    if age_days < 2:
        return None
    shown = newest.tz_convert(ZoneInfo("Europe/Madrid")).strftime("%Y-%m-%d")
    return html.Div(f"⚠ {subject} es del {shown} (hace {age_days} días): la fuente lleva tiempo sin novedades.", className="text-warning small mt-3 mb-0")


def render_bundles_sub_tab(df, now=None):
    if not DATA_LOADED_SUCCESSFULLY.get("bundles", False) or df.empty:
        return dbc.Alert(
            "Sin datos de packs todavía o no se pudieron cargar.",
            color="info",
            className="mt-3 alert-info",
        )

    table_header = [
        html.Thead(
            html.Tr(
                [
                    html.Th("Título"),
                    html.Th("Tienda"),
                    html.Th("Precio"),
                    html.Th("Nº de juegos"),
                    html.Th("Caduca"),
                ]
            )
        )
    ]
    table_body_rows = []
    shown = df.head(100)
    # The two keyless sources together are under a hundred; fifty hid the IsThereAnyDeal bundles behind Humble's dated
    # rows. The bundles of GG.deals (T-405) share the same hundred.
    for row in shown.to_dict("records"):
        table_body_rows.append(
            html.Tr(
                [
                    html.Td(
                        html.A(
                            cell(row, "title"),
                            href=row.get("link"),
                            target="_blank",
                        )
                    ),
                    html.Td(cell(row, "store")),
                    html.Td(_bundle_price(row)),
                    html.Td(cell(row, "game_count_numeric")),
                    html.Td(format_display_date(row.get("expiry_date"))),
                ]
            )
        )
    table_body = [html.Tbody(table_body_rows)]
    table = dbc.Table(
        table_header + table_body,
        bordered=True,
        hover=True,
        responsive=True,
        striped=True,
        size="sm",
        color="dark",
        className="table-responsive mt-3",
    )
    # IsThereAnyDeal dates its bundles by publication (Humble's rows have no such date): the note is about that feed.
    # GG.deals dates its bundles and prices them in euros as well, so its rows are left out: a bundle of today there
    # would pass a feed that went quiet for a live one.
    own = df.loc[df["store"].ne(_GGDEALS_STORE)] if "store" in df.columns else df
    euro_rows = own[own["currency"] == "EUR"] if "currency" in own.columns else own
    note = _quiet_source_note(euro_rows, "published_date", "El pack más reciente", now)
    credit = _ggdeals_credit(shown)
    parts = [part for part in (note, table, credit) if part is not None]
    # A list when a note goes above the table or a credit comes below it; the table alone otherwise, as it always was
    return parts if len(parts) > 1 else parts[0]


def render_deals_sub_tab(df, now=None):
    if not DATA_LOADED_SUCCESSFULLY.get("deals", False) or df.empty:
        return dbc.Alert(
            "Sin datos de ofertas todavía o no se pudieron cargar.",
            color="info",
            className="mt-3 alert-info",
        )

    table_header = [
        html.Thead(
            html.Tr(
                [
                    html.Th("Título"),
                    html.Th("Tienda"),
                    html.Th("Precio nuevo"),
                    html.Th("Precio anterior"),
                    html.Th("Descuento"),
                    html.Th("Publicado"),
                ]
            )
        )
    ]
    table_body_rows = []
    for row in df.head(50).to_dict("records"):
        discount_display = f"{int(row.get('discount_numeric', 0))}%" if pd.notna(row.get("discount_numeric")) else "N/A"
        table_body_rows.append(
            html.Tr(
                [
                    html.Td(
                        html.A(
                            cell(row, "title"),
                            href=row.get("link"),
                            target="_blank",
                        )
                    ),
                    html.Td(cell(row, "store")),
                    html.Td(_money(row.get("price_new_numeric"), row.get("currency"))),
                    html.Td(_money(row.get("price_old_numeric"), row.get("currency"))),
                    html.Td(discount_display),
                    html.Td(format_display_date(row.get("published_date"))),
                ]
            )
        )
    table_body = [html.Tbody(table_body_rows)]
    table = dbc.Table(
        table_header + table_body,
        bordered=True,
        hover=True,
        responsive=True,
        striped=True,
        size="sm",
        color="dark",
        className="table-responsive mt-3",
    )
    note = _quiet_source_note(df, "published_date", "La oferta más reciente", now)
    return [note, table] if note is not None else table


def render_giveaways_sub_tab(df):
    if not DATA_LOADED_SUCCESSFULLY.get("giveaways", False):
        return dbc.Alert("No se pudieron leer los juegos gratis.", color="info", className="mt-3 alert-info")
    if df.empty:
        return dbc.Alert("No hay ningún juego gratis para reclamar ahora mismo.", color="info", className="mt-3 alert-info")

    rows = [
        html.Tr(
            [
                html.Td(html.A(cell(row, "title"), href=row.get("link"), target="_blank")),
                html.Td(format_display_date(row.get("expiry_date"))),
            ]
        )
        for row in df.head(50).to_dict("records")
    ]
    return dbc.Table(
        [html.Thead(html.Tr([html.Th("Juego"), html.Th("Vence")])), html.Tbody(rows)],
        bordered=True,
        hover=True,
        responsive=True,
        striped=True,
        size="sm",
        color="dark",
        className="table-responsive mt-3",
    )


def render_trending_sub_tab(df):
    if not DATA_LOADED_SUCCESSFULLY.get("trending", False) or df.empty:
        return dbc.Alert(
            "Sin datos de tendencias de Itch.io todavía o no se pudieron cargar.",
            color="info",
            className="mt-3 alert-info",
        )

    table_header = [
        html.Thead(
            html.Tr(
                [
                    html.Th("Título"),
                    html.Th("Autor"),
                    html.Th("Precio"),
                    # No reliable date for trending games, so not included
                ]
            )
        )
    ]
    table_body_rows = []
    for row in df.head(50).to_dict("records"):
        # "Gratis" is for a price the page stated as free ("Free", 0): a record the ETL builds from a link alone
        # carries no price at all, and its cell says so
        price = row.get("price")
        stated = price is not None and not pd.isna(price) and str(price).strip() != ""
        amount = row.get("price_numeric")
        price_display = "N/A" if not stated or pd.isna(amount) else ("Gratis" if amount == 0.0 else f"${amount:.2f}")
        table_body_rows.append(
            html.Tr(
                [
                    html.Td(
                        html.A(
                            cell(row, "title"),
                            href=row.get("link"),
                            target="_blank",
                        )
                    ),
                    html.Td(cell(row, "author")),
                    html.Td(price_display),
                ]
            )
        )
    table_body = [html.Tbody(table_body_rows)]
    return dbc.Table(
        table_header + table_body,
        bordered=True,
        hover=True,
        responsive=True,
        striped=True,
        size="sm",
        color="dark",
        className="table-responsive mt-3",
    )


# --- Price trackers: a shell per subtab, filled by its controller ---
def _tracker_id(key: str) -> str:
    """The id prefix of the components of a tracker subtab ("games-eshop-jp")."""
    return f"games-{key.replace('_', '-')}"


def render_tracker_sub_tab(key: str) -> list:
    """The shell of a tracker subtab: its filters and an empty container its controller fills.

    The container carries the spinner of ``loading_zone`` (T-521), pinned to the window: it shows while its controller reads the files.
    """
    tracker = GAME_TRACKERS[key]
    ident = _tracker_id(key)
    filters = [
        dbc.Col(
            dcc.Dropdown(
                id=f"{ident}-min-discount",
                options=[{"label": "Cualquier descuento", "value": 0}] + [{"label": f"{percent} % de descuento o más", "value": percent} for percent in _TRACKER_DISCOUNTS],
                value=tracker["default_discount"],  # where the filter starts; nothing writes this value afterwards
                clearable=False,
                labels=DROPDOWN_LABELS,
            ),
            md=3,
            className="mb-2",
        ),
        dbc.Col(dcc.Dropdown(id=f"{ident}-platform", options=[], placeholder="Todas las plataformas", clearable=True, labels=DROPDOWN_LABELS), md=3, className="mb-2"),
    ]
    if "regions" in tracker:  # only the gift cards: a card is worth something to an account of its own region
        filters.append(
            dbc.Col(
                dcc.Dropdown(
                    id=f"{ident}-region",
                    options=[{"label": label, "value": value} for label, value in tracker["regions"]] + [{"label": "Todas las regiones", "value": _ALL_REGIONS}],
                    value=tracker["default_region"],  # where the filter starts; nothing writes this value afterwards
                    clearable=False,
                    labels=DROPDOWN_LABELS,
                ),
                md=3,
                className="mb-2",
            )
        )
    return [
        dbc.Row(filters, className="mt-3 mb-3"),
        loading_zone(html.Div(id=f"{ident}-content"), pinned=True),
        # Set by the controller: it tells a later visit that the table on screen is the one the filters ask for
        dcc.Store(id=f"{ident}-rendered", data=False),
    ]


def _items_last_seen(rows: list[dict[str, Any]], repo: BaseRepository[Any]) -> pd.Timestamp | None:
    """When the items of a file were last seen: its newest ``last_seen_at``, else the moment the file was written.

    None when neither tells (a file without a stamp that cannot be dated): such a file is shown.
    """
    stamps = pd.to_datetime([row["last_seen_at"] for row in rows if isinstance(row.get("last_seen_at"), str)], errors="coerce", utc=True, format="mixed")
    if not stamps.empty and not pd.isna(stamps.max()):
        return stamps.max()
    try:
        return pd.Timestamp(repo.data_path.stat().st_mtime, unit="s", tz="UTC")
    except OSError:
        return None


def _not_renewed_note(not_renewed: dict[str, pd.Timestamp], now: pd.Timestamp) -> html.P | None:
    """The line that names the files left out of the table because nothing renews them; None when there is none."""
    if not not_renewed:
        return None
    names = []
    for file_name, seen in not_renewed.items():
        days = (now - seen).days
        day = seen.tz_convert(ZoneInfo("Europe/Madrid")).strftime("%Y-%m-%d")
        names.append(f"{_KEYED_FILE_SOURCES.get(file_name, file_name)} (visto por última vez el {day}, hace {days} día{'s' if days != 1 else ''})")
    text = "⚠ Sin renovar y fuera de la tabla: " + "; ".join(names) + ". Sus ofertas pueden haber terminado: con su clave configurada de nuevo, la tienda vuelve a la tabla."
    return html.P(text, className="text-warning small mt-3 mb-0")


def _tracker_frame(key: str, now: pd.Timestamp | None = None) -> tuple[pd.DataFrame | None, dict[str, pd.Timestamp]]:
    """The records of a tracker as one frame, the best discount first, and the files of it that nothing renews.

    The frame is None when none of its files could be read. The key shops read one file per source. A file that is
    not there is a source whose key the user has not set, not an error; a file that cannot be read, or whose being
    there cannot be told, says so and is left out while the others are shown.

    A file that needs a key (``more_files``) whose items were last seen ``KEYED_FILE_STALE_AFTER_HOURS`` ago or
    more is not merged: its deals are not the deals of now. It is the second value instead, by file name with the
    moment its items were last seen, so that the subtab can say it was left out. Nothing deletes it.
    """
    tracker = GAME_TRACKERS[key]
    moment = _utc_now() if now is None else pd.Timestamp(now)
    frames = []
    not_renewed: dict[str, pd.Timestamp] = {}
    for file_name, repo in tracker["repos"].items():
        try:
            if not repo.is_available():
                continue
            data = repo.get()
        except Exception as e:  # broad by design: a file the dashboard cannot read is left out of the table
            logger.error(f"Error ({tracker['name']} tracker, {file_name}): {error_text(e)}")
            continue
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            continue
        rows = [row for row in results if isinstance(row, dict)]
        if rows and file_name in tracker.get("more_files", ()):
            seen = _items_last_seen(rows, repo)
            if seen is not None and (moment - seen).total_seconds() / 3600 >= KEYED_FILE_STALE_AFTER_HOURS:
                not_renewed[file_name] = seen
                continue
        frames.append(pd.json_normalize(rows))
    if not frames:
        return None, not_renewed
    frame = pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]
    if frame.empty or "discount_pct" not in frame.columns:
        return frame, not_renewed
    frame["discount_pct"] = pd.to_numeric(frame["discount_pct"], errors="coerce")
    if "sale_end" in frame.columns:
        # Each source writes the day its own way (a date, or the moment the sale ends): parsed one by one, since
        # a column read as of one format turns every other date into none
        frame["sale_end"] = pd.to_datetime(frame["sale_end"], errors="coerce", utc=True, format="mixed")
    # The best discount first; among equals, the sale that ends first. A row without a date or a discount goes last.
    order = ["discount_pct"] + (["sale_end"] if "sale_end" in frame.columns else [])
    return frame.sort_values(order, ascending=[False] + [True] * (len(order) - 1), na_position="last", kind="stable").reset_index(drop=True), not_renewed


def _filter_tracker(frame: pd.DataFrame, min_discount: Any, platform: Any, region: Any = None) -> pd.DataFrame:
    """The rows at ``min_discount`` percent off or more, on ``platform`` when one is chosen, of ``region`` when one is chosen."""
    if frame.empty:
        return frame
    if min_discount:
        frame = frame[frame["discount_pct"] >= int(min_discount)]
    if platform:
        frame = frame[frame["platform"].astype(str) == platform]
    if region and region != _ALL_REGIONS and "region_scope" in frame.columns:
        frame = frame[frame["region_scope"].astype(str) == region]
    return frame


def _hidden_by_region(frame: pd.DataFrame, regions: tuple[tuple[str, str], ...], region: Any) -> list[str]:
    """What the region filter leaves out, for the counts line: ["3 de Europa ocultas"], in Spanish as the filter is.

    A card of a region the filter does not name counts in a second clause, so that nothing hidden goes unsaid.
    """
    if not region or region == _ALL_REGIONS or "region_scope" not in frame.columns:
        return []
    scopes = frame["region_scope"].fillna("").astype(str)
    named = [value for _label, value in regions]
    clauses = []
    for label, value in regions:
        count = 0 if value == region else int((scopes == value).sum())
        if count:
            clauses.append(f"{count} de {label} {'oculta' if count == 1 else 'ocultas'}")
    others = int((~scopes.isin(named)).sum())  # a global card, one without a region: neither España nor Europa
    if others:
        clauses.append(f"{others} de otras regiones {'oculta' if others == 1 else 'ocultas'}")
    return [" y ".join(clauses)]


def _yen_with_euros(row: dict[str, Any], column: str, amount: Any) -> str | None:
    """A yen price with its euros beside it ("23,45 € (4.100 ¥)"); None when the record carries no euros."""
    euros = row.get(f"{column}_eur")
    if euros is None or pd.isna(euros):
        return None
    return f"{_spanish_number(float(euros))} € ({_spanish_number(float(amount), 0)} ¥)"


# The regions the ETLs write, in English (games_tracker_common.py), in the dashboard's language (T-297). One that is
# not here is shown as the source writes it.
REGION_NAMES_ES = {
    "spain": "España",
    "europe": "Europa",
    "global": "Mundo",
    "worldwide": "Mundo",
    "rest of world": "Resto del mundo",
    "united states": "Estados Unidos",
    "united kingdom": "Reino Unido",
    "japan": "Japón",
    "germany": "Alemania",
    "france": "Francia",
    "italy": "Italia",
    "canada": "Canadá",
    "australia": "Australia",
}


def _region_es(value: Any) -> str:
    """A region as the table names it: Spanish when it is one of the known ones, the source's own words otherwise."""
    text = str(value).strip()
    return REGION_NAMES_ES.get(text.casefold(), text)


def _tracker_cell(row: dict[str, Any], column: str) -> html.Td:
    """One cell of a tracker table: a link for the title, a price with its currency, the day for a date, a region in Spanish.

    Only the title wraps. A date or a price broken over two lines ("2026-11-" over "28") does not read as one.
    """
    value: Any = row.get(column)
    missing = value is None or (not isinstance(value, str) and pd.isna(value))
    if column == "title":
        title = "N/A" if missing else str(value)
        return html.Td(html.A(title, href=row.get("url"), target="_blank") if row.get("url") else title)
    if column in ("base_price", "sale_price"):
        text = None if missing else _yen_with_euros(row, column, value) or _tracker_money(value, row.get("currency"))
        return html.Td(text or "N/A", className="fw-bold text-nowrap" if column == "sale_price" else "text-nowrap")
    if column == "discount_pct":
        text = "N/A" if missing else f"{int(value)}%"
    elif column == "sale_end":
        text = format_display_date(value)
    elif column == "region":
        text = "N/A" if missing else _region_es(value)
    else:
        text = "N/A" if missing else str(value)
    return html.Td(text, className="text-nowrap")


def render_tracker_content(
    key: str,
    frame: pd.DataFrame,
    min_discount: Any = 0,
    platform: Any = None,
    region: Any = None,
    not_renewed: dict[str, pd.Timestamp] | None = None,
    now: pd.Timestamp | None = None,
) -> list:
    """What a tracker subtab shows once its file was read: a line of context, the table or the reason there is none.

    ``not_renewed`` names, by file, the sources left out of the frame because nothing renews their file; when there
    is one, the first line says so.
    """
    tracker = GAME_TRACKERS[key]
    note = tracker["note"](frame) if callable(tracker["note"]) else tracker["note"]  # a note may state what is in the records
    note_paragraph = html.P(note, className="text-muted small mt-2 mb-0")
    left_out = _not_renewed_note(not_renewed or {}, _utc_now() if now is None else pd.Timestamp(now))
    opening = [left_out] if left_out is not None else []
    if frame.empty:
        return [*opening, dbc.Alert(tracker["empty"], color="info", className="mt-3 alert-info"), note_paragraph]
    rows = _filter_tracker(frame, min_discount, platform, region)
    context = [f"{len(rows)} de {len(frame)} {tracker['what']}" if len(rows) != len(frame) else f"{len(frame)} {tracker['what']}"]
    if min_discount:
        context.append(f"con {int(min_discount)} % de descuento o más")
    if platform:
        context.append(f"en {platform}")
    if "regions" in tracker:
        context += _hidden_by_region(frame, tracker["regions"], region)  # the line says what the region filter hides
    context.append("los mayores descuentos primero" + (f", se muestran {TRACKER_ROWS}" if len(rows) > TRACKER_ROWS else ""))
    line = html.P(" · ".join(context), className="text-muted small mt-3 mb-0")
    if rows.empty:
        return [*opening, line, dbc.Alert("Ninguna fila coincide con estos filtros.", color="info", className="mt-3 alert-info"), note_paragraph]
    columns = tracker["columns"]
    table = dbc.Table(
        [
            html.Thead(html.Tr([html.Th(heading, className="text-nowrap") for _column, heading in columns])),
            html.Tbody([html.Tr([_tracker_cell(row, column) for column, _heading in columns]) for row in cast("list[dict[str, Any]]", rows.head(TRACKER_ROWS).to_dict("records"))]),  # a CSV's columns are str
        ],
        bordered=True,
        hover=True,
        responsive=True,
        striped=True,
        size="sm",
        color="dark",
        className="table-responsive mt-3",
    )
    return [*opening, line, table, note_paragraph]


def _tracker_controller(key: str):
    """The callback of one tracker subtab; built per subtab so that it closes over its own key."""
    tracker = GAME_TRACKERS[key]

    def table(active_tab: str, min_discount: Any, platform: Any, region: Any, rendered: bool) -> tuple[Any, Any, Any]:
        """The table of the subtab for the request at hand: ``region`` is None for a subtab without a region filter."""
        idle = (dash.no_update, dash.no_update, dash.no_update)
        if active_tab != tracker["tab_id"]:
            return idle  # another subtab was opened
        if rendered and list(dash.ctx.triggered_prop_ids) == ["games-sub-tabs.active_tab"]:
            return idle  # back on a subtab whose table is still on screen
        moment = _utc_now()
        frame, not_renewed = _tracker_frame(key, moment)
        if frame is None:
            # Not marked as rendered: the next visit asks again, and shows the table once the file is there
            alert = dbc.Alert(f"No se pudieron cargar los datos de {tracker['name']}, o no hay datos todavía.", color="info", className="mt-3 alert-info")
            left_out = _not_renewed_note(not_renewed, moment)
            return ([left_out, alert] if left_out is not None else alert), dash.no_update, False
        platforms = frame["platform"].value_counts().index.tolist() if "platform" in frame.columns else []
        options = [{"label": str(name), "value": str(name)} for name in platforms]  # the most frequent first
        return render_tracker_content(key, frame, min_discount, platform, region, not_renewed, moment), options, True

    def update_with_region(active_tab, min_discount, platform, region, rendered):
        """The table of the subtab, for the request that opened it or changed one of its filters."""
        return table(active_tab, min_discount, platform, region, rendered)

    def update_without_region(active_tab, min_discount, platform, rendered):
        """The same, for a subtab whose region filter is not one of the inputs of its controller."""
        return table(active_tab, min_discount, platform, None, rendered)

    # The region filter of the gift cards is an Input of its own, before the state (see register_games_callbacks):
    # its controller takes one argument more
    return update_with_region if "regions" in tracker else update_without_region


def register_games_callbacks(app: dash.Dash) -> None:
    """Wire the three tracker subtabs: nothing of them is read before one is opened or one of its filters changes."""
    for key in GAME_TRACKERS:
        ident = _tracker_id(key)
        region_filter = [Input(f"{ident}-region", "value")] if "regions" in GAME_TRACKERS[key] else []
        app.callback(
            Output(f"{ident}-content", "children"),
            Output(f"{ident}-platform", "options"),
            Output(f"{ident}-rendered", "data"),
            Input("games-sub-tabs", "active_tab"),
            Input(f"{ident}-min-discount", "value"),
            Input(f"{ident}-platform", "value"),
            *region_filter,
            State(f"{ident}-rendered", "data"),
            prevent_initial_call=True,
        )(_tracker_controller(key))


def render_games_tab():
    # Load fresh data each time
    load_all_games_data()

    # Check if any data was loaded at all to provide a general message
    if not any(DATA_LOADED_SUCCESSFULLY.values()):
        # Check if it's because files are missing vs other errors
        all_files_missing = True
        for key in ALL_GAMES_DATA:
            file_path = get_data_path("games", f"{key}.json")  # Adjust filename if needed
            # Special handling for bundles, etc.
            if key == "bundles":
                file_path = get_data_path("games", "bundles.json")
            if key == "trending":
                file_path = get_data_path("games", "itchio_trending.json")

            if file_exists(file_path):  # A bit simplified, assumes direct mapping for check
                all_files_missing = False
                break
        # The trackers load on their own (register_games_callbacks): with a file of theirs present the tab shows
        # its subtabs, and each says for itself what it could load.
        tracker_files = [repo.data_path for _tracker in GAME_TRACKERS.values() for repo in _tracker["repos"].values()]
        if not any(file_exists(path) for path in tracker_files):
            if all_files_missing:
                return html.Div(
                    [
                        html.H3("Games", className="mb-3"),
                        dbc.Alert(
                            "Faltan todos los archivos de datos de juegos. Ejecuta los ETL correspondientes.",
                            color="danger",
                            className="alert-danger",
                        ),
                    ]
                )
            return html.Div(
                [
                    html.H3("Games", className="mb-3"),
                    dbc.Alert(
                        "No se pudieron cargar los datos de juegos o no hay datos. Revisa la consola para más detalles.",
                        color="warning",
                        className="alert-warning",
                    ),
                ]
            )

    return html.Div(
        [
            # "Games" is the main tab's name, the one the user chose (T-248); the subtabs are Spanish, and a name that
            # is a source's proper name stays (Nintendo eShop JP, Itch.io)
            html.H3("Games", className="mb-3"),
            dbc.Tabs(
                id="games-sub-tabs",
                # Without it the bar sets its active tab on mount, and that alone would call the tracker controllers
                active_tab="subtab-deals",
                children=[
                    dbc.Tab(
                        label="💰 Ofertas",
                        tab_id="subtab-deals",
                        children=render_deals_sub_tab(ALL_GAMES_DATA["deals"]),
                    ),
                    dbc.Tab(
                        label="🎁 Juegos gratis",
                        tab_id="subtab-giveaways",
                        children=render_giveaways_sub_tab(ALL_GAMES_DATA["giveaways"]),
                    ),
                    dbc.Tab(
                        label="📦 Packs",
                        tab_id="subtab-bundles",
                        children=render_bundles_sub_tab(ALL_GAMES_DATA["bundles"]),
                    ),
                    dbc.Tab(
                        label="🔥 Tendencias de Itch.io",
                        tab_id="subtab-trending",
                        children=render_trending_sub_tab(ALL_GAMES_DATA["trending"]),
                    ),
                    # The trackers are shells here; register_games_callbacks fills them when they are opened
                    dbc.Tab(label="Nintendo eShop JP", tab_id="subtab-eshop-jp", children=render_tracker_sub_tab("eshop_jp")),
                    dbc.Tab(label="Tiendas de claves", tab_id="subtab-key-shops", children=render_tracker_sub_tab("key_shops")),
                    dbc.Tab(label="Tarjetas regalo", tab_id="subtab-gift-cards", children=render_tracker_sub_tab("gift_cards")),
                ],
            ),
        ]
    )


def build_test_app() -> dash.Dash:
    """A stand-alone app with this tab alone, for ``python -m src.web.dashboard.components.games_tab``.

    Loads every source first and logs what it found: the tab renders the
    module-level frames.
    """
    load_all_games_data()

    files = {
        "deals": "deals.json",
        "giveaways": "giveaways.json",
        "bundles": "bundles.json, humblebundles.json and ggdeals_bundles.json",
        "trending": "itchio_trending.json",
    }
    for key, df in ALL_GAMES_DATA.items():
        status = "loaded" if DATA_LOADED_SUCCESSFULLY[key] else "not loaded or empty"
        logger.debug(f"Games Test: Data for '{key}' {status} - {len(df)} records.")
        if key in files and not DATA_LOADED_SUCCESSFULLY[key] and df.empty:
            logger.debug(f"  Check if {DATA_BASE_PATH}{files[key]} exists and is valid.")

    app = dash.Dash(__name__, external_stylesheets=[dbc.themes.BOOTSTRAP])
    app.layout = dbc.Container(render_games_tab(), fluid=True, className="py-4")
    register_games_callbacks(app)
    return app


if __name__ == "__main__":
    # Standalone test: the data is loaded before the server starts
    build_test_app().run(debug=True, port=8057)
