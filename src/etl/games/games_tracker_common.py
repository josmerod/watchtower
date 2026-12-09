"""Shared helpers of the game price trackers: eShop JP sales, key-shop deals and gift cards.

The trackers read pages that their sites serve to any anonymous visitor, one request per address and run.
``fetch_page`` does not retry: when a site refuses (403, 429, any other error status) the run stops and
reports it, and the file of the previous run stays where the dashboard reads it. A page answered with 200
that is not the one a parser reads ends the run the same way (``SourceError``): only a listing that is whole
and holds no offer is an empty run, which keeps the previous file too.

The file of the run before is read whole before a tracker asks its site, and one that is there and cannot be
read whole ends the run with its error: ``first_detected_at`` is what only that file holds (T-496).

A key-shop deal has one shape whoever sells it (``key_shop_record``): this shop, Fanatical, IsThereAnyDeal.
Fanatical and IsThereAnyDeal need a key the user opts into; without it their run skips, and
``note_run_without_key`` says so in one line.
"""

from __future__ import annotations

import html
import json
import math
import os
import re
import sys
import time
from datetime import UTC, datetime
from typing import Any

import pandas as pd
import requests
from pydantic import ValidationError

from src.etl.previous_file import read_previous
from src.models.price_tracker import KeyShopDeal
from src.utils.file_system import ensure_directories, get_project_root
from src.utils.logging import get_logger

logger = get_logger(__name__)

# The sites answer 403 to the default client of the library; this one names the app, as games_get_deals.py does
HEADERS = {
    "User-Agent": "Watchtower/1.0 (https://github.com/josmerod/watchtower)",
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,ja;q=0.8,en;q=0.7",
}
REQUEST_TIMEOUT = 30
PAUSE_SECONDS = 1.0  # between two requests


class SourceError(Exception):
    """A source could not be read: the run gives up and the previous file stays."""


class SourceRefused(SourceError):
    """The site answered with an error status. Asking again is not an option: the run reports it."""


def fetch_page(url: str, pause: float = PAUSE_SECONDS) -> str:
    """GET *url* once and return the body as UTF-8 text. Nothing here retries.

    Raises:
        SourceRefused: the status is an error (403 and 429 included).
        SourceError: there was no answer (connection error, timeout).
    """
    time.sleep(pause)
    try:
        response = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        # Not from the request error: an error raised over one gives its class alone to error_text, and a log line says of
        # this error what error_text gives (T-410). The message of the request error, which names the address, stays out of it
        raise SourceError(f"{url}: no answer ({type(exc).__name__})") from None
    if response.status_code >= 400:
        raise SourceRefused(f"{url}: HTTP {response.status_code}")
    return response.content.decode("utf-8", errors="replace")


def to_amount(value: Any) -> float | None:
    """A price as a number: 4931, "4100", "45.39", "45,39 €", "1.234,56"; None when it is none of these.

    A lone comma followed by two digits at most is a decimal separator; otherwise it groups thousands.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    text = re.sub(r"[^\d.,]", "", str(value).replace("\xa0", ""))
    if not re.fullmatch(r"\d+(?:[.,]\d+)*", text):
        return None
    if "," in text and "." in text:
        decimal_mark = "," if text.rfind(",") > text.rfind(".") else "."
        text = text.replace("." if decimal_mark == "," else ",", "").replace(decimal_mark, ".")
    elif "," in text:
        head, _, tail = text.partition(",")
        text = f"{head}.{tail}" if len(tail) <= 2 else text.replace(",", "")
    return float(text)


def discount_pct(base: float | None, sale: float | None) -> int | None:
    """Percent off *base* at *sale*, rounded half up; None without two positive prices or without a discount."""
    if base is None or sale is None or base <= 0 or sale <= 0 or sale >= base:
        return None
    return math.floor((1 - sale / base) * 100 + 0.5)


# --- Regions ---
# The region a key or a gift card is sold for, as the trackers record it: one English label whatever the source
# called it (Eneba says "España", Instant Gaming "Europe" or "ES"). What matters is whether a Spanish account
# can redeem it.
_REGION_LABELS = {
    "spain": "Spain",
    "españa": "Spain",
    "espana": "Spain",
    "es": "Spain",
    "europe": "Europe",
    "europa": "Europe",
    "emea": "Europe",  # the codes Eneba uses are spain, europe, emea, global and row
    "global": "Global",
    "worldwide": "Global",
    "row": "Rest of world",
    "rest of world": "Rest of world",
    "united states": "United States",
    "estados unidos": "United States",
    "usa": "United States",
    "us": "United States",
    "united kingdom": "United Kingdom",
    "reino unido": "United Kingdom",
    "uk": "United Kingdom",
    "japan": "Japan",
    "japón": "Japan",
    "jp": "Japan",
    "germany": "Germany",
    "alemania": "Germany",
    "france": "France",
    "italy": "Italy",
    "canada": "Canada",
    "australia": "Australia",
}
_REGION_SCOPES = {"spain": "spain", "europe": "europe", "global": "global", "rest of world": "global"}


def region_label(raw: Any) -> str | None:
    """The region in English ("Spain", "Europe", "Global"), the source's own words when unknown, None when absent."""
    if not raw or not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    return _REGION_LABELS.get(text.lower(), text)


def region_scope(label: str | None) -> str:
    """ "spain", "europe", "global", "other" or "unknown": a Spanish account redeems the first three."""
    if not label:
        return "unknown"
    return _REGION_SCOPES.get(label.lower(), "other")


# --- Records ---
def utc_now_iso(now: datetime | None = None) -> str:
    """The moment of the run in ISO 8601, UTC."""
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat()


def tracker_paths(name: str) -> tuple[str, str]:
    """The JSON and the CSV a tracker writes under data/games/."""
    folder = os.path.join(get_project_root(), "data/games")
    return os.path.join(folder, f"{name}.json"), os.path.join(folder, f"{name}.csv")


def previous_records(name: str) -> list[dict[str, Any]]:
    """The records of the file of the run before, by tracker; [] when there is no file yet.

    ``first_detected_at`` is what only that file holds: a file that is there and cannot be read whole ends the reading with its error
    before anything is asked or written (T-496). Until 2026-12-09 it gave nothing, with no line, and the run wrote the file again with
    every record detected anew.

    Raises:
        ETLError: The file of the run before is there and cannot be read whole.
    """
    json_path, _ = tracker_paths(name)
    return read_previous(json_path, what="list of records", shape=list, each=dict, logger=logger) or []


def note_run_without_key(what: str, env_key: str, output_name: str) -> None:
    """Say in one line that a run went without its key: an information, or a warning once a file is there.

    While the source never wrote a file, the line is an information: a user who has not opted in has no failed
    run to look at. When the file of a run that had the key is still under data/games/, it is a warning: that
    file has outlived its key, nothing rewrites it, and the line is the only place that says so (T-394). The
    file is named by its name: no path and no address goes into the log.
    """
    if os.path.exists(tracker_paths(output_name)[0]):
        logger.warning(f"{what} ETL skipped: {env_key} is not set, and the file an earlier run wrote with it ({output_name}.json) is still on disk: the file has outlived its key and nothing renews it")
    else:
        logger.info(f"{what} ETL skipped: {env_key} is not set")


def stamp_records(records: list[dict[str, Any]], key_field: str, previous: list[dict[str, Any]], now_iso: str) -> list[dict[str, Any]]:
    """Add ``first_detected_at`` (kept from *previous* for a record already seen) and ``last_seen_at``."""
    first_seen = {str(row[key_field]): row["first_detected_at"] for row in previous if row.get(key_field) is not None and row.get("first_detected_at")}
    for row in records:
        row["first_detected_at"] = first_seen.get(str(row.get(key_field)), now_iso)
        row["last_seen_at"] = now_iso
    return records


def key_shop_record(**fields: Any) -> dict[str, Any]:
    """A key-shop deal in the shape every key-shop source shares (``KeyShopDeal``); ValueError when it is not one.

    The key-shop sources build their records through this, so their files hold the same keys with the same
    types and the Key Shops subtab reads them as one table.

    The ValueError says in one line which field is wrong and what it asks ("url: Input should be a valid string").
    Pydantic's framing is left out of it: the count of errors, every refused value repeated after ``input_value=``,
    and the address of its documentation. The sources log this message (T-394).
    """
    try:
        return KeyShopDeal.model_validate(fields).model_dump()
    except ValidationError as exc:
        said = []
        for error in exc.errors(include_url=False, include_context=False, include_input=False):
            field = ".".join(str(part) for part in error["loc"])  # empty when the model as a whole is refused
            what = error["msg"].removeprefix("Value error, ")  # pydantic's prefix on what a validator raised
            said.append(f"{field}: {what}" if field else what)
        raise ValueError("; ".join(said)) from None  # not from the ValidationError: a traceback of it prints its message


def save_frame(frame: pd.DataFrame, name: str) -> bool:
    """Write *frame* to data/games/<name>.json and .csv; False when a write failed.

    The JSON is replaced in one step, so a failed write leaves the previous file whole for the dashboard.
    """
    json_path, csv_path = tracker_paths(name)
    partial_path = f"{json_path}.partial"
    try:
        ensure_directories(["data/games"])
        frame.to_json(partial_path, orient="records", date_format="iso")
        os.replace(partial_path, json_path)
        frame.to_csv(csv_path, index=False, sep="|", date_format="%Y-%m-%dT%H:%M:%SZ")
    except OSError as e:
        logger.error(f"Error saving {name} data: {e}", exc_info=True)
        return False
    except Exception as e:  # broad by design: pandas DataFrame/CSV serialization of scraped data
        logger.error(f"An unexpected error occurred while saving {name}: {e}", exc_info=True)
        return False
    logger.info(f"{name} saved to {json_path} and {csv_path}")
    return True


def finish(records: list[dict[str, Any]], name: str, what: str) -> None:
    """Save the records of a run, the best discount first, or keep the last good file when there are none.

    Exits with 1 when the write fails: the exit code tells the scheduler whether the run produced a file.
    """
    if not records:
        logger.warning(f"No {what} to record: the previous {name}.json stays as it was")
        return
    frame = pd.DataFrame(records)
    if not save_frame(frame.sort_values("discount_pct", ascending=False, kind="stable"), name):
        sys.exit(1)
    logger.info(f"{name}: {len(frame)} records")


# --- Instant Gaming ---
# The shop renders its shelves as product tiles and states the facts of a product in its page: schema.org
# microdata and ``window.productModel``. A tile has the price and the discount label but not the regular price.
IG_BASE = "https://www.instant-gaming.com"
_IG_ARTICLE = re.compile(r'<article\s+class="\s*item\s*"\s*>(.*?)</article>', re.S)
# The container the tiles of a shelf or of a selection live in, and the only mark that tells a listing from
# any other page the shop answers with 200. Two captures of the real pages back it (the fixtures
# ``instant_gaming_daily_deals.html`` and ``instant_gaming_gift_cards_shelf.html``; a guard test pins that
# both still carry the class). A false alarm is what a run does the day the shop renames the class while its
# tiles stay the same: every shelf fails with one clear line ("Instant Gaming: the page holds no listing"),
# a failed run that keeps the previous file, never a silent one.
_IG_LISTING = re.compile(r'class="[^"]*\blisting-items\b[^"]*"')
_IG_PRODUCT_MODEL = re.compile(r"window\.productModel\s*=\s*(\{[^\n]*?\})\s*;")


def parse_ig_tiles(page: str) -> list[dict[str, Any]]:
    """The product tiles of a listing page: url and title always; discount label and price when there is a sale.

    A tile without a price is out of stock. A listing that holds no tile is empty (``[]``): a day without an
    offer. SourceError when no tile could be read because the page holds no listing, or because its tiles are
    not the ones read here: the shop answered 200 with something else, and only the shape of the page tells
    that from an empty shelf.
    """
    tiles: list[dict[str, Any]] = []
    blocks = _IG_ARTICLE.findall(page)
    for block in blocks:
        link = re.search(r'<a\s+class="cover\s*"\s+href="([^"]+)"', block)
        title = re.search(r'class="title"[^>]*\btitle="([^"]*)"', block)
        if not link or not title:
            continue
        discount = re.search(r'class="discount">\s*-(\d+)%', block)
        price = re.search(r'class="\s*price\s*">\s*([\d.,]+)&nbsp;', block)
        tiles.append(
            {
                "url": html.unescape(link.group(1)).split("?")[0],
                "title": html.unescape(title.group(1)),
                "discount_label": int(discount.group(1)) if discount else None,
                "price": to_amount(price.group(1)) if price else None,
            }
        )
    if not tiles:
        if not _IG_LISTING.search(page):
            raise SourceError("Instant Gaming: the page holds no listing")
        if blocks:
            raise SourceError(f"Instant Gaming: the listing holds {len(blocks)} tiles and none could be read")
    return tiles


def parse_ig_product(page: str) -> dict[str, Any] | None:
    """What a product page states, or None when the page is not a product.

    ``name``, ``store`` (where the key redeems: Steam, Nintendo eShop...), ``price``, ``regular_price``,
    ``currency``, ``in_stock`` and ``price_valid_until``, the date the shop stops honouring the price.
    """
    model_match = _IG_PRODUCT_MODEL.search(page)
    if model_match is None:
        return None
    try:
        model = json.loads(model_match.group(1))
    except ValueError as exc:
        raise SourceError(f"Instant Gaming: product model is not JSON ({type(exc).__name__})") from exc

    def meta(prop: str) -> list[str]:
        return [html.unescape(value) for value in re.findall(r'<meta\s+itemprop="%s"\s+content="([^"]*)"' % re.escape(prop), page)]

    def first(prop: str) -> str | None:
        values = meta(prop)
        return values[0] if values else None

    availability = meta("availability")
    currency = first("priceCurrency")
    return {
        "id": model.get("prod_id"),
        "name": first("name"),
        "store": first("gamePlatform"),
        "price": to_amount(model.get("price")) if model.get("price") is not None else to_amount(first("price")),
        "regular_price": to_amount(model.get("retail")),
        "currency": currency or "EUR",
        "in_stock": bool(model.get("has_stock")) and any("InStock" in value for value in availability),
        "price_valid_until": first("priceValidUntil"),
    }


def split_ig_title(title: str | None) -> tuple[str, str | None]:
    """A product title without its region suffix, and that suffix ("Syberia 2 - Europe" -> "Syberia 2", "Europe").

    Only a known region word after the last " - " is a suffix: a title keeps every other ending.
    """
    if not title:
        return "", None
    name, separator, suffix = title.rpartition(" - ")
    if not separator or suffix.strip().lower() not in _REGION_LABELS:
        return title.strip(), None
    return name.strip(), _REGION_LABELS[suffix.strip().lower()]
