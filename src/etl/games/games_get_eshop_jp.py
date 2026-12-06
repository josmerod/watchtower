"""Fetches the games on sale at the Japanese Nintendo eShop with their regular price (My Nintendo Store JP).

The store publishes two things that together make a record:

- the sale listing, ``https://store-jp.nintendo.com/list/software/?isSale=true&softType=TITLE&srule=most-popular&page=N``
  (18 titles a page, the most popular first; the regular price is not in it);
- the price API, ``https://api.ec.nintendo.com/v1/price?country=JP&lang=ja&ids=<nsuid>,<nsuid>...``
  (regular price, sale price and the sale window of up to 50 titles).

Both answer an anonymous client, and the store's robots.txt allows every page to crawlers. Prices are recorded
in yen as the store states them, and next to them in euros at the European Central Bank reference rate of the
day (``exchange_rates``): every record carries the rate and its date. The discount is computed from the two
prices and the store's own label ("25%OFF") is kept beside it for comparison.

A record says nothing about the lowest price a title has ever had: this repository keeps no price history, so
no "historic low" label is shown.
"""

import json
import re
import sys
from typing import Any

from src.etl.games.exchange_rates import current_rate, to_eur
from src.etl.games.games_tracker_common import (
    SourceError,
    discount_pct,
    fetch_page,
    finish,
    logger,
    previous_records,
    stamp_records,
    to_amount,
    utc_now_iso,
)
from src.exceptions.base import error_frames, error_text
from src.models.price_tracker import ExchangeRate

LISTING_URL = "https://store-jp.nintendo.com/list/software/"
LISTING_PARAMS = "isSale=true&softType=TITLE&srule=most-popular"
# The 180 most popular of about 2,260 titles on sale. The whole listing is 126 pages and 46 price calls a run.
LISTING_PAGES = 10
PRICE_URL = "https://api.ec.nintendo.com/v1/price"
PRICE_BATCH = 50  # from the 51st id on the API answers 400 "Over ids limit number"
SHOP = "My Nintendo Store JP"
CURRENCY = "JPY"
OUTPUT_NAME = "eshop_jp_deals"

_MOBIFY_SCRIPT = re.compile(r'<script id="mobify-data" type="application/json">(.*?)</script>', re.S)
_LABEL_PERCENT = re.compile(r"(\d+)\s*%")


def parse_listing_page(html: str) -> list[dict[str, Any]]:
    """The tiles of a listing page: the state the store ships inside its HTML.

    Each tile keeps the nsuid, the title, the platform, the sale price and the discount label the store shows.

    SourceError when the page is not a listing: no embedded state, a state without a product list, or a list
    that holds items and not one with the id the prices are joined on. A list that is there and empty is an
    answer: a page without titles.
    """
    match = _MOBIFY_SCRIPT.search(html)
    if match is None:
        raise SourceError("sale listing: no embedded state in the page")
    try:
        state = json.loads(match.group(1))
        queries = state["__PRELOADED_STATE__"]["__reactQuery"]["queries"]
    except (ValueError, KeyError, TypeError) as exc:
        raise SourceError(f"sale listing: unexpected embedded state ({type(exc).__name__})") from exc
    for query in queries if isinstance(queries, list) else []:
        data = query.get("state", {}).get("data") if isinstance(query, dict) else None
        if isinstance(data, dict) and isinstance(data.get("resultProducts"), list):
            listed = data["resultProducts"]
            tiles = [tile for tile in listed if isinstance(tile, dict) and tile.get("id")]
            if listed and not tiles:
                # Items are there and not one can be read: the page is not the listing this parser reads
                raise SourceError(f"sale listing: the product list holds {len(listed)} items and none states its id")
            logger.debug(f"sale listing: page {data.get('pagingInfo', {}).get('currentPage')}: {len(tiles)} titles")
            return tiles
    raise SourceError("sale listing: the embedded state has no product list")


def platform_of(tile: dict[str, Any]) -> str:
    """The console a title runs on, from the store's own classification.

    ``BEE`` is native Nintendo Switch 2 software. ``HAC`` is Nintendo Switch software; when the store also
    flags ``includesSuperPlatform``, the title is the "Nintendo Switch 2 Edition" of a Switch game.
    """
    code = tile.get("productClassCode")
    if code == "BEE":
        return "Nintendo Switch 2"
    if code == "HAC":
        return "Nintendo Switch 2 Edition" if tile.get("includesSuperPlatform") else "Nintendo Switch"
    return "Unknown"


def _yen(value: Any) -> int | None:
    """A price in whole yen: the currency has no minor unit and the API states whole yen."""
    amount = to_amount(value)
    return int(amount) if amount is not None and amount > 0 else None


def parse_prices(payload: Any) -> dict[str, dict[str, Any]]:
    """The price API answer as ``nsuid -> prices and sale window``; a title without a sale price stays out.

    SourceError when the answer holds no list of prices, or a list whose entries are there and not one states
    its title: it is not the answer of the API. SourceError too when entries are there and not one states a
    sale price: the listing puts these titles on sale, so the answer is not the one this parser reads (T-394).
    A list that is there and empty is an answer.
    """
    prices: dict[str, dict[str, Any]] = {}
    entries = payload.get("prices") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        raise SourceError(f"price API: no list of prices in the answer ({type(entries).__name__})")
    titled = [entry for entry in entries if isinstance(entry, dict) and entry.get("title_id") is not None]
    if entries and not titled:
        # Entries are there and not one is one of this API: the answer is not the one this parser reads
        raise SourceError(f"price API: the list holds {len(entries)} entries and none states a title id")
    for entry in titled:
        discount = entry.get("discount_price")
        regular = entry.get("regular_price")
        if not isinstance(discount, dict) or not isinstance(regular, dict):
            continue
        prices[str(entry.get("title_id"))] = {
            "base_price": _yen(regular.get("raw_value")),
            "sale_price": _yen(discount.get("raw_value")),
            "sale_start": discount.get("start_datetime"),
            "sale_end": discount.get("end_datetime"),
            "sales_status": entry.get("sales_status"),
        }
    if titled and not prices:
        # The listing puts these titles on sale, each with a label: an answer that states no sale price for one of them is not the one this parser reads, and ``finish`` used to end the run with exit 0 over it (T-394)
        raise SourceError(f"price API: the list holds {len(titled)} entries and none states a sale price")
    return prices


def parse_price_answer(body: str) -> dict[str, dict[str, Any]]:
    """The body of a price API answer as ``parse_prices`` reads it.

    SourceError when the body is not JSON: an error page served with 200 is not an answer of the API, and
    the run reports the class of the fault in one line instead of ending on a traceback.
    """
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise SourceError(f"price API: the answer is not JSON ({type(exc).__name__})") from exc
    return parse_prices(payload)


def build_records(tiles: list[dict[str, Any]], prices: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """One record per title that the price API reports on sale; the discount is computed, the label kept beside it."""
    records: list[dict[str, Any]] = []
    for tile in tiles:
        price = prices.get(str(tile.get("id")))
        if price is None:
            continue
        discount = discount_pct(price["base_price"], price["sale_price"])
        if discount is None:
            continue
        label_match = _LABEL_PERCENT.search(str(tile.get("saleLabel") or ""))
        # The store truncates its label (72%OFF for 299 out of 1098 yen); one point of difference is that
        if label_match and abs(int(label_match.group(1)) - discount) > 1:
            logger.warning(f"{tile.get('name')}: computed {discount}% off, the store labels it {label_match.group(1)}% off")
        nsuid = str(tile["id"])
        records.append(
            {
                "nsuid": nsuid,
                "title": tile.get("name"),
                "shop": SHOP,
                "platform": platform_of(tile),
                "base_price": price["base_price"],
                "sale_price": price["sale_price"],
                "currency": CURRENCY,
                "discount_pct": discount,
                "source_discount_label": tile.get("saleLabel"),
                "sale_start": price["sale_start"],
                "sale_end": price["sale_end"],
                # "onsale" or "preorder": the store discounts some titles before their release
                "sales_status": price["sales_status"],
                "manufacturer": tile.get("manufacturerName"),
                "url": f"https://store-jp.nintendo.com/item/software/D{nsuid}",
            }
        )
    return records


def collect(previous: list[dict[str, Any]], now_iso: str) -> list[dict[str, Any]]:
    """Read the first ``LISTING_PAGES`` pages of the sale listing and price their titles in batches.

    SourceError when titles state a sale price and not one could be read as a deal: the amounts are then not the
    ones this module reads, and ``finish`` would keep the previous file with the exit code 0 over a run that read
    nothing (T-394).
    """
    # The same nsuid can come back twice; a dict keeps the first tile of each
    tiles: dict[str, dict[str, Any]] = {}
    pages = 0
    for page in range(1, LISTING_PAGES + 1):
        page_tiles = parse_listing_page(fetch_page(f"{LISTING_URL}?{LISTING_PARAMS}&page={page}"))
        if not page_tiles:
            logger.info(f"sale listing: page {page} has no titles, stopping there")
            break
        pages = page
        for tile in page_tiles:
            tiles.setdefault(str(tile["id"]), tile)
    ids = list(tiles)
    logger.info(f"sale listing: {len(ids)} titles on sale in {pages} pages")

    prices: dict[str, dict[str, Any]] = {}
    for start in range(0, len(ids), PRICE_BATCH):
        batch = ",".join(ids[start : start + PRICE_BATCH])
        prices.update(parse_price_answer(fetch_page(f"{PRICE_URL}?country=JP&lang=ja&ids={batch}")))
    records = build_records(list(tiles.values()), prices)
    if prices and not records:
        # Sale prices are stated and not one could be read as a deal, the day the API renames its amount: nothing was read, and ``finish`` used to end the run with exit 0 over it (T-394)
        raise SourceError(f"price API: {len(prices)} titles state a sale price and none could be read as a deal")
    logger.info(f"price API: {len(prices)} titles with a sale price, {len(records)} with a discount")
    return stamp_records(records, "nsuid", previous, now_iso)


def add_euros(records: list[dict[str, Any]], rate: ExchangeRate | None) -> list[dict[str, Any]]:
    """Write next to the yen of every record its euros, and the rate and the day they come from.

    Without a rate (the API is down and none was ever kept) the five fields are None: the record keeps its
    shape, and the dashboard shows the yen alone.
    """
    for record in records:
        record["base_price_eur"] = to_eur(record.get("base_price"), rate) if rate else None
        record["sale_price_eur"] = to_eur(record.get("sale_price"), rate) if rate else None
        record["fx_rate"] = rate.rate if rate else None
        record["fx_rate_date"] = rate.date if rate else None
        record["fx_rate_source"] = rate.source if rate else None
    return records


def main() -> None:
    """Read the store once; the exit code tells the scheduler whether the file is fresh."""
    logger.info("Starting eShop JP sales ETL")
    try:
        now_iso = utc_now_iso()
        records = collect(previous_records(OUTPUT_NAME), now_iso)
        if records:  # nothing to convert, nothing to ask
            add_euros(records, current_rate(now_iso))  # once the store was read: one rate for the whole file
    except SourceError as e:
        # A store that refused or did not answer leaves its previous file in place: a failed run, not a quiet one
        # The class of the source error and what its message says once its address is cut (T-410)
        logger.error(f"eShop JP sales ETL failed: {error_text(e)}")
        sys.exit(1)
    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The run ends here without raising the error again: its frames stay, where its traceback used to be printed (T-410)
        logger.error(f"eShop JP sales ETL failed: {error_text(e)}\n{error_frames(e)}")
        sys.exit(1)
    finish(records, OUTPUT_NAME, "games on sale")
    logger.info("eShop JP sales ETL completed")


if __name__ == "__main__":
    main()
