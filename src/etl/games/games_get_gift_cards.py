"""Fetches the gaming gift cards sold under their face value: Nintendo eShop, PlayStation Store and Xbox Live.

Two shops publish their gift-card shelves to any visitor, and their robots.txt allows these pages:

- Eneba: ``https://www.eneba.com/es/store/<category>`` (20 cards a page; the region is on each card and the
  page links to the next one);
- Instant Gaming: ``https://www.instant-gaming.com/es/<platform>/tarjetas-regalo/`` (the cards of a platform),
  then the page of each card for its region and its stock.

A gift card is worth what it says on it, so the base price is the face value in the card's name and the
discount is computed from it; the regular price the shop lists is kept beside it. In-game currency shares
the same shelves and is left out. Prices stay in euros, the currency of both shops. No shop gives an end
date for a card price, so none is recorded.

A record says nothing about the lowest price a card has ever had: this repository keeps no price history, so
no "historic low" or "lowest price seen" label is recorded or shown.

A shelf that cannot be read costs that shelf: its line is logged as an error, the cards of the other shelves
are saved, and the run fails only when not one shelf could be read.
"""

import html
import json
import re
import sys
from collections.abc import Callable
from functools import partial
from typing import Any

from src.etl.games.games_tracker_common import (
    IG_BASE,
    SourceError,
    discount_pct,
    fetch_page,
    finish,
    logger,
    parse_ig_product,
    parse_ig_tiles,
    previous_records,
    region_label,
    region_scope,
    split_ig_title,
    stamp_records,
    to_amount,
    utc_now_iso,
)
from src.exceptions.base import error_frames, error_text

OUTPUT_NAME = "gift_card_deals"

ENEBA_BASE = "https://www.eneba.com"
# The largest of the three shelves has 43 products
ENEBA_CATEGORIES = ("nintendo-gift-cards", "psn-gift-cards", "xbox-gift-cards")
ENEBA_MAX_PAGES = 3
ENEBA_PLATFORMS = {"Nintendo": "Nintendo eShop", "PSN": "PlayStation Store", "Xbox Live": "Xbox Live"}
_ENEBA_PRICE = 'price({"currency":"EUR"})'
_ENEBA_MSRP = 'msrp({"currency":"EUR"})'

IG_CATEGORIES = (("nintendo", "Nintendo eShop"), ("playstation", "PlayStation Store"), ("xbox", "Xbox Live"))

_APOLLO_SCRIPT = re.compile(r'<script id="__APOLLO_STATE__"[^>]*>(.*?)</script>', re.S)
_ANCHOR = re.compile(r"<a\b([^>]*)>")
_NEXT_LINK = re.compile(r'<a\b[^>]*\brel="next"[^>]*>')
# "Tarjeta Nintendo eShop 50 EUR Key SPAIN", "Tarjeta regalo de PlayStation Store 20€ - España"
_FACE_VALUE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:EUR|€)", re.I)
_CARD_WORD = re.compile(r"tarjeta|card|saldo|gift|voucher", re.I)


def face_value_eur(name: str) -> float | None:
    """The euros a gift card is worth, from its name; None when the name is not a card with a value."""
    match = _FACE_VALUE.search(name)
    if match is None or not _CARD_WORD.search(name):
        return None
    return to_amount(match.group(1))


def _cents(block: Any) -> float | None:
    """A Eneba money block (cents) as euros."""
    amount = to_amount(block.get("amount")) if isinstance(block, dict) else None
    return amount / 100 if amount is not None else None


def _product_links(page: str) -> dict[str, str]:
    """Card name -> product path, from the anchors of the page (the path is not derived from the card's id)."""
    links: dict[str, str] = {}
    for attrs in _ANCHOR.findall(page):
        title = re.search(r'\btitle="([^"]*)"', attrs)
        href = re.search(r'\bhref="([^"]*)"', attrs)
        if title and href and href.group(1).startswith("/es/") and "/store/" not in href.group(1):
            links[html.unescape(title.group(1))] = html.unescape(href.group(1))
    return links


def build_eneba_card(product: dict[str, Any], auction: dict[str, Any], href: str | None) -> dict[str, Any] | None:
    """One discounted card from its product and the cheapest offer; None for anything that is not one."""
    kind = product.get("type")
    if not isinstance(kind, dict) or kind.get("value") != "GIFTCARD":
        return None  # a subscription or a game points pack
    name = str(product.get("name") or "")
    face_value = face_value_eur(name)
    price = _cents(auction.get(_ENEBA_PRICE))
    discount = discount_pct(face_value, price)
    if face_value is None or price is None or discount is None or discount < 1:
        return None  # no face value in the name, no offer, or not a whole percent under what it is worth
    regions = product.get("regions") if isinstance(product.get("regions"), list) else []
    code = regions[0].get("code") if regions and isinstance(regions[0], dict) else None
    drm = (product.get("drm") or {}).get("name") if isinstance(product.get("drm"), dict) else None
    label = auction.get("msrpDiscountPercent")
    region = region_label(code)
    return {
        "card_id": f"eneba:{product.get('shortId') or href}",
        "title": name,
        "shop": "Eneba",
        "platform": ENEBA_PLATFORMS.get(drm or "", "Unknown"),
        "region": region,
        "region_scope": region_scope(region),
        "base_price": face_value,
        "base_source": "face_value",
        "regular_price": _cents(auction.get(_ENEBA_MSRP)),
        "sale_price": price,
        "currency": (auction.get(_ENEBA_PRICE) or {}).get("currency") or "EUR",
        "discount_pct": discount,
        "source_discount_label": f"-{label}%" if label is not None else None,
        "in_stock": bool(auction.get("isInStock")),
        "url": f"{ENEBA_BASE}{href}" if href else None,
    }


def parse_eneba_page(page: str) -> tuple[list[dict[str, Any]], str | None]:
    """The discounted cards of a shelf page and the address of the next page, if the page links to one.

    SourceError when the page is not a shelf: no embedded state, a state without the list of products of a
    search, or a list whose products the state holds none of. A shelf without a card has that list, empty.
    A product of the list that the state does not hold is left out; the others still state their cards.
    """
    match = _APOLLO_SCRIPT.search(page)
    if match is None:
        raise SourceError("Eneba: no embedded state in the page")
    try:
        state = json.loads(match.group(1))
    except ValueError as exc:
        raise SourceError(f"Eneba: embedded state is not JSON ({type(exc).__name__})") from exc
    root = state.get("ROOT_QUERY") if isinstance(state, dict) else None
    search = next((value for key, value in root.items() if key.startswith("search(") and isinstance(value, dict)), None) if isinstance(root, dict) else None
    edges = ((search or {}).get("results") or {}).get("edges")
    if not isinstance(edges, list):  # the cards come only from that list: the shop answered 200 with another page
        raise SourceError("Eneba: the embedded state holds no search with a list of products")
    links = _product_links(page)
    cards = []
    held = 0  # the products of the list that the state holds
    for edge in edges:
        node = edge.get("node", {}).get("__ref") if isinstance(edge, dict) else None
        product = state.get(node) if isinstance(node, str) else None
        if not isinstance(product, dict):
            continue  # the entry names no product of the state: a product to skip, not a page that cannot be read
        held += 1
        auction_ref = (product.get("cheapestAuction") or {}).get("__ref")
        auction = state.get(auction_ref) if isinstance(auction_ref, str) else {}
        card = build_eneba_card(product, auction if isinstance(auction, dict) else {}, links.get(str(product.get("name"))))
        if card:
            cards.append(card)
    if edges and not held:
        # Products are listed and the state holds none: the page is not the shelf this parser reads
        raise SourceError(f"Eneba: the listing holds {len(edges)} products and the state holds none")
    next_link = _NEXT_LINK.search(page)
    href = re.search(r'href="([^"]+)"', next_link.group(0)) if next_link else None
    return cards, html.unescape(href.group(1)) if href else None


def read_eneba_shelf(category: str) -> list[dict[str, Any]]:
    """Read the first pages of one shelf until the page has no next one: the cards it states under their face value."""
    cards: list[dict[str, Any]] = []
    next_url: str | None = f"{ENEBA_BASE}/es/store/{category}"
    for _ in range(ENEBA_MAX_PAGES):
        if next_url is None:
            break
        page_cards, next_url = parse_eneba_page(fetch_page(next_url))
        cards.extend(page_cards)
    logger.info(f"Eneba {category}: {len(cards)} cards under their face value")
    return cards


def build_ig_card(tile: dict[str, Any], product: dict[str, Any], face_value: float, shelf: str) -> dict[str, Any] | None:
    """One discounted card from its tile and its page; None when it cannot be bought under its face value."""
    price = product.get("price") if product.get("price") is not None else tile.get("price")
    discount = discount_pct(face_value, price)
    if discount is None or discount < 1 or not product.get("in_stock"):
        return None
    title, region = split_ig_title(product.get("name") or tile.get("title"))
    label = tile.get("discount_label")
    if label is not None and abs(label - discount) > 1:
        # The shelf is cached and its label lags: the page of the card has the price of now
        logger.info(f"{tile['title']}: computed {discount}% off, the shelf labels it {label}% off")
    return {
        "card_id": f"instant-gaming:{product.get('id')}",
        "title": title,
        "shop": "Instant Gaming",
        "platform": shelf,  # the shelf says the platform; the page names the store the key redeems on ("Microsoft Store")
        "region": region,
        "region_scope": region_scope(region),
        "base_price": face_value,
        "base_source": "face_value",
        "regular_price": product.get("regular_price"),
        "sale_price": price,
        "currency": product.get("currency") or "EUR",
        "discount_pct": discount,
        "source_discount_label": f"-{label}%" if label is not None else None,
        "in_stock": True,
        "url": tile.get("url"),
    }


def read_ig_shelf(slug: str, shelf: str) -> list[dict[str, Any]]:
    """Read one gift-card shelf of Instant Gaming, then the page of every card with a face value.

    SourceError when the shelf holds tiles and not one of them is a card with a price: nothing of it could
    be read. A shelf without a tile is an answer.
    """
    cards: list[dict[str, Any]] = []
    tiles = parse_ig_tiles(fetch_page(f"{IG_BASE}/es/{slug}/tarjetas-regalo/"))
    # In-game currency and add-ons share the shelf; a tile without a price is out of stock
    on_the_shelf = [(tile, value) for tile in tiles if (value := face_value_eur(tile["title"])) is not None and tile.get("price") is not None]
    if tiles and not on_the_shelf:
        raise SourceError(f"Instant Gaming: the {slug} shelf holds {len(tiles)} tiles and none is a card with a price")
    for tile, face_value in on_the_shelf:
        product = parse_ig_product(fetch_page(tile["url"]))
        if product is None:
            # The card by its title: the line says which one, and never the address of its page (T-410)
            raise SourceError(f"Instant Gaming: {tile.get('title') or 'an unknown card'} has no product model")
        card = build_ig_card(tile, product, face_value, shelf)
        if card:
            cards.append(card)
    logger.info(f"Instant Gaming {slug}: {len(cards)} cards under their face value")
    return cards


def collect(previous: list[dict[str, Any]], now_iso: str) -> list[dict[str, Any]]:
    """Read every shelf once, each on its own.

    A shelf that cannot be read is logged with an error and costs that shelf alone: the cards of the shelves
    that answered are saved. SourceError, the first of them, when not one shelf could be read: the run fails
    and the previous file stays. A shelf that answers that it holds no card was read.

    Their errors are not collected: the count of the shelves that could not be read is kept, and the first of
    their errors, which the run raises when the count is that of the shelves (T-410).

    The shelf is the unit (a category of Eneba, a platform of Instant Gaming), as the feed is the unit of the
    news ETLs: a refused page of one shop says nothing about the shelves of the other.
    """
    shelves: list[tuple[str, Callable[[], list[dict[str, Any]]]]] = [(f"Eneba shelf {category}", partial(read_eneba_shelf, category)) for category in ENEBA_CATEGORIES]
    shelves += [(f"Instant Gaming shelf {slug}", partial(read_ig_shelf, slug, platform)) for slug, platform in IG_CATEGORIES]
    cards: list[dict[str, Any]] = []
    unreadable = 0  # the shelves that could not be read
    first: SourceError | None = None  # the error of the first of them
    for shelf, read in shelves:
        try:
            cards.extend(read())
        except SourceError as e:
            # One shelf that cannot be read is not the run: the others still state their cards
            # The shelf by its name and the type of the error: the message of a source error names the address of its page (T-410)
            logger.error(f"Could not read the {shelf}: {error_text(e)}")
            unreadable += 1
            first = first or e
    if shelves and unreadable == len(shelves):
        # The second arm is for the type checker: the count and the error are kept together, so a count as long as the shelves has one
        raise first if first is not None else SourceError("not one shelf could be read")
    if unreadable:
        logger.warning(f"{unreadable} of {len(shelves)} shelves could not be read; the cards of the others are saved")
    # A card that moves from one page to the next between two requests comes back twice; the first one stays
    unique: dict[str, dict[str, Any]] = {}
    for card in cards:
        unique.setdefault(str(card["card_id"]), card)
    return stamp_records(list(unique.values()), "card_id", previous, now_iso)


def main() -> None:
    """Read both shops once; the exit code tells the scheduler whether the file is fresh."""
    logger.info("Starting gift card deals ETL")
    try:
        records = collect(previous_records(OUTPUT_NAME), utc_now_iso())
    except SourceError as e:
        # A shop that refused or did not answer leaves its previous file in place: a failed run, not a quiet one
        # The class of the source error and what its message says once its address is cut (T-410)
        logger.error(f"Gift card deals ETL failed: {error_text(e)}")
        sys.exit(1)
    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The run ends here without raising the error again: its frames stay, where its traceback used to be printed (T-410)
        logger.error(f"Gift card deals ETL failed: {error_text(e)}\n{error_frames(e)}")
        sys.exit(1)
    finish(records, OUTPUT_NAME, "gift cards under their face value")
    logger.info("Gift card deals ETL completed")


if __name__ == "__main__":
    main()
