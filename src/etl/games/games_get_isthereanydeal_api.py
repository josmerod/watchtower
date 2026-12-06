"""Fetches the current deals IsThereAnyDeal lists, through its API v2 (``API_ITAD_KEY``).

IsThereAnyDeal documents the API at ``https://docs.isthereanydeal.com`` and gives a key to each app registered
at ``https://isthereanydeal.com/apps/my/``. The key travels in the ``ITAD-API-Key`` header, never in the
address. ``GET /deals/v2`` answers the deals of the list its own site shows: each game once, at the store with
the best price among those that have it on sale. This module asks for Spain (``country=ES``: euros), at Steam,
Epic Game Store, GOG, Humble Store, GreenManGaming and Fanatical, the 200 deepest discounts first. That is one
request a run, far from the limit of the API (1,000 in five minutes).

Without ``API_ITAD_KEY`` the run skips: one line in the log, the exit code 0, nothing written; the line is a
warning when ``isthereanydeal_deals.json`` is still there from a run that had the key, because that file has
outlived its key and nothing renews it. With a key the API refuses, the run fails: the exit code tells the
scheduler so. What is written is the shape every key-shop
deal shares (``KeyShopDeal``), so the Key Shops subtab shows these deals next to Instant Gaming's and
Fanatical's. A deal that asks for a voucher code is left out: a record cannot carry the code, and the price is
not one without it. The API says nothing about the region a key is sold for, and neither does the record.

The link is kept as the API gives it, affiliate tag included: the terms of the API forbid changing the data.
They also ask for a link back, which the Key Shops subtab gives.

The API states with each deal the lowest price it has ever seen (``historyLow``) and flags the deals at one
(``flag``). None of that is recorded: this repository keeps no price history, so it shows no "historic low"
label of its own and repeats none from a source.
"""

import os
import sys
from typing import Any

import requests

from src.etl.games.games_tracker_common import (
    HEADERS,
    REQUEST_TIMEOUT,
    SourceError,
    discount_pct,
    finish,
    key_shop_record,
    logger,
    note_run_without_key,
    previous_records,
    stamp_records,
    to_amount,
    utc_now_iso,
)
from src.exceptions.base import error_frames, error_text

ENV_KEY = "API_ITAD_KEY"
API_URL = "https://api.isthereanydeal.com/deals/v2"
KEY_HEADER = "ITAD-API-Key"
OUTPUT_NAME = "isthereanydeal_deals"
MAX_DEALS = 200  # the ceiling of ``limit`` in the API: one request reads the deepest discounts
COUNTRY = "ES"  # the country whose prices are answered, in euros
SHOPS = (61, 16, 35, 37, 36, 6)  # Steam, Epic Game Store, GOG, Humble Store, GreenManGaming, Fanatical: the IDs of /service/shops/v1
SORT = "-cut"  # the deepest discount first
_SHOPS_PARAM = ",".join(str(shop) for shop in SHOPS)  # the API takes the IDs as one comma-separated value


def deals_url() -> str:
    """The address asked, with its parameters: the key is not among them, so a log may hold this."""
    return f"{API_URL}?country={COUNTRY}&limit={MAX_DEALS}&sort={SORT}&shops={_SHOPS_PARAM}"


def fetch_deals(api_key: str) -> list[dict[str, Any]]:
    """Ask the API once for the deals on its list; SourceError when it refused, did not answer, or answered no deal.

    An exception a request raised is not repeated in the message: its class says what happened (a timeout, a
    refused connection) without quoting anything the request carried, the key's header among it.
    """
    params: dict[str, str | int] = {"country": COUNTRY, "limit": MAX_DEALS, "sort": SORT, "shops": _SHOPS_PARAM}
    try:
        response = requests.get(API_URL, params=params, headers={**HEADERS, KEY_HEADER: api_key}, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        raise SourceError(f"{deals_url()}: no answer ({type(exc).__name__})") from None
    if response.status_code != 200:
        hints = {401: ", the key was not accepted", 403: ", the key was not accepted", 429: ", the API is limiting this key"}
        raise SourceError(f"{deals_url()}: HTTP {response.status_code}{hints.get(response.status_code, '')}")
    try:
        payload = response.json()
    except ValueError:
        raise SourceError(f"{deals_url()}: the answer is not JSON") from None
    listed = payload.get("list") if isinstance(payload, dict) else None
    if not isinstance(listed, list):  # the schema of the API makes ``list`` a required array
        raise SourceError(f"{deals_url()}: the answer holds no list of deals ({type(listed).__name__})")
    items = [item for item in listed if isinstance(item, dict)]
    if listed and not items:
        # The list holds entries and not one is a deal object: nothing was read (an empty list is an answer). ``[]``
        # used to end the run with exit 0, the way a list with nothing on sale does
        raise SourceError(f"{deals_url()}: the list holds {len(listed)} entries and none is an object")
    if isinstance(payload, dict) and payload.get("hasMore"):
        logger.info(f"IsThereAnyDeal: its list goes on past these {MAX_DEALS}; the deepest discounts come first")
    return items


def platform_of(deal: dict[str, Any]) -> str:
    """What a deal runs on: a computer by the platforms the API names ("PC", "PC & Mac", "Mac", "Linux")."""
    names = {str(platform.get("name") or "").lower() for platform in deal.get("platforms") or [] if isinstance(platform, dict)}
    if "windows" in names:
        return "PC & Mac" if any("mac" in name for name in names) else "PC"
    if any("mac" in name for name in names):
        return "Mac"
    return "Linux" if any("linux" in name for name in names) else "Unknown"


def build_record(item: dict[str, Any]) -> dict[str, Any] | None:
    """One deal of the list; None when it is none this shape can hold: a voucher price, no discount, no name."""
    deal = item.get("deal")
    if not isinstance(deal, dict):
        return None
    if deal.get("voucher"):
        return None  # the price asks for a code the record cannot carry
    price: dict[str, Any] = deal.get("price") or {}
    regular: dict[str, Any] = deal.get("regular") or {}
    base_price, sale_price = to_amount(regular.get("amount")), to_amount(price.get("amount"))
    discount = discount_pct(base_price, sale_price)
    if discount is None:
        return None
    cut = deal.get("cut")
    if isinstance(cut, (int, float)) and abs(int(cut) - discount) > 1:
        logger.warning(f"{item.get('title')}: computed {discount}% off, IsThereAnyDeal says {int(cut)}% off")
    shop: dict[str, Any] = deal.get("shop") or {}  # the schema makes it an object; an answer without one names no store
    drm = [str(entry["name"]) for entry in deal.get("drm") or [] if isinstance(entry, dict) and entry.get("name")]
    try:
        return key_shop_record(
            deal_id=f"isthereanydeal:{item.get('id')}:{shop.get('id')}",  # a game at one store: the store with the best price
            title=str(item.get("title") or ""),
            shop=str(shop.get("name") or ""),
            deal_type="best_price",
            platform=platform_of(deal),
            store=", ".join(drm) or None,
            region=None,  # the API does not say which region a key is sold for
            region_scope="unknown",
            base_price=base_price,
            sale_price=sale_price,
            currency=price.get("currency") or "EUR",
            discount_pct=discount,
            source_discount_label=f"-{int(cut)}%" if isinstance(cut, (int, float)) else None,
            sale_end=deal.get("expiry"),
            in_stock=True,
            url=deal.get("url"),  # as the API gives it: its terms forbid changing the data
        )
    except ValueError as exc:
        logger.warning(f"IsThereAnyDeal: {item.get('title') or item.get('id')} is not recorded: {exc}")
        return None


def build_records(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The deals among the items of the list, in the order the API lists them."""
    return [record for record in (build_record(item) for item in items) if record]


def collect(api_key: str, previous: list[dict[str, Any]], now_iso: str) -> list[dict[str, Any]]:
    """Read the list once and build the deals; the key goes into the request and into nothing else.

    SourceError when the list holds deals and not one could be recorded: nothing was read then, the way it is the
    day the API stops naming the link of a deal, and ``finish`` would keep the previous file with the exit code 0
    over it (T-394). An empty list is an answer.
    """
    items = fetch_deals(api_key)
    records = build_records(items)
    if items and not records:
        raise SourceError(f"{deals_url()}: the list holds {len(items)} deals and none could be recorded")
    left_out = len(items) - len(records)
    logger.info(f"IsThereAnyDeal: {len(records)} deals among {len(items)} listed" + (f", {left_out} left out (a voucher price, no discount, or a field the shape needs)" if left_out else ""))
    return stamp_records(records, "deal_id", previous, now_iso)


def main() -> None:
    """Read the list once; the exit code tells the scheduler whether the file is fresh."""
    api_key = os.getenv(ENV_KEY)
    if not api_key:
        note_run_without_key("IsThereAnyDeal", ENV_KEY, OUTPUT_NAME)
        return  # one line and the exit code 0: a user who has not opted in has no failed run to look at
    logger.info("Starting IsThereAnyDeal ETL")
    try:
        records = collect(api_key, previous_records(OUTPUT_NAME), utc_now_iso())
    except SourceError as e:
        # A source that refused (a key it does not take included) or did not answer: a failed run, not a quiet one
        # The class of the source error and what its message says once its address is cut (T-410)
        logger.error(f"IsThereAnyDeal ETL failed: {error_text(e)}")
        sys.exit(1)
    except Exception as e:  # broad by design: whole-pipeline wrapper (fetch + parse + save)
        # The run ends here without raising the error again: its frames stay, where its traceback used to be printed (T-410)
        # The key is not replaced by hand in this line any more: an error of a request gives its class alone, and no message
        # is printed unreplaced in the frames below it
        logger.error(f"IsThereAnyDeal ETL failed: {error_text(e)}\n{error_frames(e)}")
        sys.exit(1)
    finish(records, OUTPUT_NAME, "IsThereAnyDeal deals")
    logger.info("IsThereAnyDeal ETL completed")


if __name__ == "__main__":
    main()
