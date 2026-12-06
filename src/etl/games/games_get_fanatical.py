"""Fetches the deals of Fanatical, the key shop, through its Affiliate Products API (``FANATICAL_API_KEY``).

Fanatical documents the API at ``https://da.fanatical.com/docs/v1``. One address, ``GET https://da.fanatical.com/api/v1/products``,
answers the products of the storefront sorted as asked; ``sort=trending-deals`` is what is discounted now. A
product states its price, its full price, its discount, where the key redeems (``drmString``), when the price
ends, and the link Fanatical wants its partners to use. The key is the ``apiKey`` query parameter. Fanatical
gives it to partners of its affiliate programme (Awin, "Fanatical Global") and asks to be written to at
``affiliates@fanatical.com`` for one; the Products API has a key of its own, distinct from the product feeds'.

Without ``FANATICAL_API_KEY`` the run skips: one line in the log, the exit code 0, nothing written; the line
is a warning when ``fanatical_deals.json`` is still there from a run that had the key, because that file has
outlived its key and nothing renews it. With a key the API refuses, the run fails: the exit code tells the
scheduler so. An error the module does not describe itself is logged by its type alone (T-397): its message
may carry the key, and no traceback is printed. The prices are the ones of the Spanish
storefront (``cc=ES``), in euros. The API says nothing about the region a key is sold for, and neither does
the record. The link is kept as the API returns it, tracking included: that is the programme's side of the
deal, and nothing here republishes the data: the dashboard shows the deals and links back to Fanatical.

The API flags some products "best-ever" or "highlighted-deal" ("the current price is the best ever price").
Neither flag is recorded: this repository keeps no price history, so it shows no "historic low" label of its
own and repeats none from a source.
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
from src.exceptions.base import error_text

ENV_KEY = "FANATICAL_API_KEY"
API_URL = "https://da.fanatical.com/api/v1/products"
SHOP = "Fanatical"
OUTPUT_NAME = "fanatical_deals"
MAX_PRODUCTS = 50  # the ceiling of ``limit`` in the API: one request reads the whole answer
PRODUCT_TYPES = "game,dlc,game-bundle"  # the values of the ``type`` parameter; a product then says "bundle"
COUNTRY = "ES"  # the storefront to price for: what a Spanish account is offered, in euros
LANGUAGE = "es"

_GAME_TYPES = ("game", "bundle", "dlc")
_CONSOLE_DRM = {"Switch": "Nintendo Switch", "Threeds": "Nintendo 3DS", "Playstation": "PlayStation", "Xbox": "Xbox"}


def products_url() -> str:
    """The address asked, without the key: the one line a log may hold."""
    return f"{API_URL}?sort=trending-deals&limit={MAX_PRODUCTS}&type={PRODUCT_TYPES}&cc={COUNTRY}&lc={LANGUAGE}"


def fetch_products(api_key: str) -> list[dict[str, Any]]:
    """Ask the API once for the products on trend as deals; SourceError when it refused, did not answer, or answered no product.

    The key travels in the query string, as the API documents. No message here repeats the address of a failed
    request or the exception it raised: both would carry the key into the logs.
    """
    params: dict[str, str | int] = {"apiKey": api_key, "sort": "trending-deals", "limit": MAX_PRODUCTS, "type": PRODUCT_TYPES, "cc": COUNTRY, "lc": LANGUAGE}
    try:
        response = requests.get(API_URL, params=params, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        raise SourceError(f"{products_url()}: no answer ({type(exc).__name__})") from None
    if response.status_code != 200:
        hint = ", the key was not accepted" if response.status_code == 401 else ""
        raise SourceError(f"{products_url()}: HTTP {response.status_code}{hint}")
    try:
        payload = response.json()
    except ValueError:
        raise SourceError(f"{products_url()}: the answer is not JSON") from None
    if not isinstance(payload, list):
        raise SourceError(f"{products_url()}: the answer is not a list of products ({type(payload).__name__})")
    products = [product for product in payload if isinstance(product, dict)]
    if payload and not products:
        # The list holds entries and not one is a product: nothing was read (an empty list is an answer). ``[]``
        # used to end the run with exit 0, the way a storefront with nothing on trend does
        raise SourceError(f"{products_url()}: the list holds {len(payload)} entries and none is an object")
    return products


def platform_of(product: dict[str, Any]) -> str:
    """What a product runs on: a console by its DRM, a computer by the operating systems it names."""
    drm = product.get("drmString")
    if drm in _CONSOLE_DRM:
        return _CONSOLE_DRM[drm]
    systems = product["operatingSystems"] if isinstance(product.get("operatingSystems"), list) else []
    if "Windows" in systems:
        return "PC & Mac" if "Mac" in systems else "PC"
    if "Mac" in systems:
        return "Mac"
    return "Linux" if "Linux" in systems else "Unknown"


def build_record(product: dict[str, Any]) -> dict[str, Any] | None:
    """One deal from a product; None when it is no game at a real discount, or not one this shape can hold."""
    if product.get("type") not in _GAME_TYPES:
        return None  # a book, software, a gift card
    if product.get("isUnMatched"):
        return None  # padding: the API adds products that match no filter when a list comes short
    base_price, sale_price = to_amount(product.get("fullPrice")), to_amount(product.get("price"))
    discount = discount_pct(base_price, sale_price)
    if discount is None:
        return None
    # A bundle priced "from" (several tiers) is recorded at that lowest price: it is the one the product page offers
    label = product.get("discountPercent")
    if isinstance(label, (int, float)) and abs(int(label) - discount) > 1:
        logger.warning(f"{product.get('name')}: computed {discount}% off, Fanatical says {int(label)}% off")
    try:
        return key_shop_record(
            deal_id=f"fanatical:{product.get('id')}",
            title=str(product.get("name") or ""),
            shop=SHOP,
            deal_type="trending_deal",
            platform=platform_of(product),
            store=product.get("drmString") or None,
            region=None,  # the API does not say which region a key is sold for
            region_scope="unknown",
            base_price=base_price,
            sale_price=sale_price,
            currency=product.get("currencyCode") or "EUR",
            discount_pct=discount,
            source_discount_label=product.get("discountPercentString"),
            sale_end=product.get("expiryDateString"),
            in_stock=True,
            url=product.get("href"),
        )
    except ValueError as exc:
        logger.warning(f"Fanatical: {product.get('name') or product.get('id')} is not recorded: {exc}")
        return None


def build_records(products: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The deals among the products, in the order the API lists them."""
    return [record for record in (build_record(product) for product in products) if record]


def collect(api_key: str, previous: list[dict[str, Any]], now_iso: str) -> list[dict[str, Any]]:
    """Read the API once and build the deals; the key goes into the request and into nothing else.

    SourceError when products that match the request are listed and not one of them is a deal: the list is then not
    the deals on trend this module reads, and ``finish`` would keep the previous file with the exit code 0 over a
    run that read nothing (T-394). An empty list is an answer, and so is a list of padding alone: the API adds
    products that match no filter when a list comes short.
    """
    products = fetch_products(api_key)
    records = build_records(products)
    matched = sum(1 for product in products if not product.get("isUnMatched"))
    if matched and not records:
        raise SourceError(f"{products_url()}: {matched} products match the request and none is a game at a discount")
    logger.info(f"Fanatical: {len(records)} deals among at most {MAX_PRODUCTS} products")
    return stamp_records(records, "deal_id", previous, now_iso)


def main() -> None:
    """Read the API once; the exit code tells the scheduler whether the file is fresh."""
    api_key = os.getenv(ENV_KEY)
    if not api_key:
        note_run_without_key("Fanatical deals", ENV_KEY, OUTPUT_NAME)
        return  # one line and the exit code 0: a user who has not opted in has no failed run to look at
    logger.info("Starting Fanatical deals ETL")
    try:
        records = collect(api_key, previous_records(OUTPUT_NAME), utc_now_iso())
    except SourceError as e:
        # A source that refused (a key it does not take included) or did not answer: a failed run, not a quiet one.
        # The class of the source error and what its message says once its address is cut (T-410)
        logger.error(f"Fanatical deals ETL failed: {error_text(e)}")
        sys.exit(1)
    except Exception as e:  # broad by design: whole-pipeline wrapper (fetch + parse + save)
        # The type alone (T-397): the message may carry the key or an address, and a traceback prints it as it was
        logger.error(f"Fanatical deals ETL failed: {type(e).__name__}")
        sys.exit(1)
    finish(records, OUTPUT_NAME, "Fanatical deals")
    logger.info("Fanatical deals ETL completed")


if __name__ == "__main__":
    main()
