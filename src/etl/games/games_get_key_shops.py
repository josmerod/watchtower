"""Fetches the daily selection of Instant Gaming, the key shop, with the regular price of every game.

The shop publishes the selection at ``https://www.instant-gaming.com/es/ofertas-del-dia/`` ("a new selection
every day, for 24 hours only"): product tiles with the price and the discount label. A tile has no regular
price; the page of each game states it (``window.productModel``), so every tile costs one more request and
the run stops at ``MAX_PRODUCTS``. robots.txt allows these pages; it closes the search pages, which list
every discount, and this module does not read them.

This is the key shop read without a credential. Fanatical and IsThereAnyDeal come in through their own
modules, when the user opts into their keys; G2A, Kinguin and Driffle are left out because what they publish
wants either an API key or a browser to be read.

The discount is computed from the two prices and the shop's label is kept beside it. The date until which
the shop honours the price is recorded when the page states it. Prices stay in euros. A record says nothing
about the lowest price a game has ever had: this repository keeps no price history, so no "historic low" or
"lowest price seen" label is recorded or shown.
"""

import sys
from typing import Any

from src.etl.games.games_tracker_common import (
    SourceError,
    discount_pct,
    fetch_page,
    finish,
    key_shop_record,
    logger,
    parse_ig_product,
    parse_ig_tiles,
    previous_records,
    region_scope,
    split_ig_title,
    stamp_records,
    utc_now_iso,
)
from src.exceptions.base import error_frames, error_text

DAILY_DEALS_URL = "https://www.instant-gaming.com/es/ofertas-del-dia/"
MAX_PRODUCTS = 40  # the selection had 35 tiles; one request each
OUTPUT_NAME = "key_shop_deals"


def split_tile_title(title: str) -> tuple[str, str | None]:
    """A tile title as its game and its device: "Little Nightmares III - PC (Steam)" -> ("Little Nightmares III", "PC").

    The shop ends a title with " - " and the device; a PC key adds the store in parentheses.
    """
    name, separator, tail = title.rpartition(" - ")
    if not separator:
        return title.strip(), None
    device = tail.partition("(")[0].strip()
    return name.strip(), device or None


def build_record(tile: dict[str, Any], product: dict[str, Any]) -> dict[str, Any] | None:
    """One deal from its tile and its page; None when there is no real discount or nothing to buy."""
    discount = discount_pct(product["regular_price"], product["price"])
    if discount is None or discount < 1 or not product["in_stock"]:
        return None
    label = tile.get("discount_label")
    if label is not None and abs(label - discount) > 1:
        logger.warning(f"{tile['title']}: computed {discount}% off, the shop labels it {label}% off")
    title, region = split_ig_title(product.get("name") or tile.get("title"))
    device = split_tile_title(tile["title"])[1]
    return key_shop_record(
        deal_id=f"instant-gaming:{product.get('id')}",
        title=title,
        shop="Instant Gaming",
        deal_type="daily_deal",
        platform=device or "Unknown",
        store=product.get("store"),
        region=region,
        region_scope=region_scope(region),
        base_price=product["regular_price"],
        sale_price=product["price"],
        currency=product.get("currency") or "EUR",
        discount_pct=discount,
        source_discount_label=f"-{label}%" if label is not None else None,
        sale_end=product.get("price_valid_until"),
        in_stock=True,
        url=tile["url"],
    )


def collect(previous: list[dict[str, Any]], now_iso: str) -> list[dict[str, Any]]:
    """Read the selection, then the page of each discounted tile.

    SourceError when the selection holds tiles and not one of them states a discount and a price: the page
    is then not the daily selection this module reads, and a run that saved ``[]`` over the last good file
    would say that the shop has no deal today. SourceError too when every page of a discounted tile was read
    and not one states a deal: nothing was read then, the way a request that failed read nothing. A selection
    without a tile is an answer (``finish`` says so).
    """
    listed = parse_ig_tiles(fetch_page(DAILY_DEALS_URL))
    tiles = [tile for tile in listed if tile["discount_label"] is not None and tile["price"] is not None]
    if listed and not tiles:
        # Tiles are there and not one could be read as a deal: nothing was read
        raise SourceError(f"Instant Gaming: the selection holds {len(listed)} tiles and none states a discount and a price")
    tiles = tiles[:MAX_PRODUCTS]
    logger.info(f"daily selection: {len(tiles)} discounted tiles")

    records: list[dict[str, Any]] = []
    for tile in tiles:
        product = parse_ig_product(fetch_page(tile["url"]))
        if product is None:
            # The game by its title: the line says which one, and never the address of its page (T-410)
            raise SourceError(f"Instant Gaming: {tile.get('title') or 'an unknown game'} has no product model")
        record = build_record(tile, product)
        if record:
            records.append(record)
    if tiles and not records:
        # The tiles say there is a discount and not one page states the two prices: the product model of the pages
        # moved. Nothing was read, and a run that ended with exit 0 here said "no deal to record" over it (T-394)
        raise SourceError(f"Instant Gaming: the selection holds {len(tiles)} discounted tiles and not one of their pages states a deal")
    logger.info(f"daily selection: {len(records)} deals with a regular price and a sale price")
    return stamp_records(records, "deal_id", previous, now_iso)


def main() -> None:
    """Read the selection once; the exit code tells the scheduler whether the file is fresh."""
    logger.info("Starting key shop deals ETL")
    try:
        records = collect(previous_records(OUTPUT_NAME), utc_now_iso())
    except SourceError as e:
        # A shop that refused or did not answer leaves its previous file in place: a failed run, not a quiet one
        # The class of the source error and what its message says once its address is cut (T-410)
        logger.error(f"Key shop deals ETL failed: {error_text(e)}")
        sys.exit(1)
    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The run ends here without raising the error again: its frames stay, where its traceback used to be printed (T-410)
        logger.error(f"Key shop deals ETL failed: {error_text(e)}\n{error_frames(e)}")
        sys.exit(1)
    finish(records, OUTPUT_NAME, "key shop deals")
    logger.info("Key shop deals ETL completed")


if __name__ == "__main__":
    main()
