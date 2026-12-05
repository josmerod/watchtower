"""ShopMania: the page a search lands on, ``https://www.shopmania.es/shopping?q=<term>``.

Investigated live on 2026-12-01 with the tool's User-Agent, one polite request per route. The home page answers
200 with no wall (``robots`` says ``index,follow``) and a plain GET form. A model name (``m705``, ``logitech m705``)
redirects (302) to the product's page: one ``div.offer-row`` per shop — the shop, its name for the product, a
price and the shipping note — under ``#prod-offers-container``, next to cards of *similar products* that are not
offers. A brand (``logitech``) redirects to a listing of 16 ``li.prod-item`` cards; an unknown term answers 200
with "no encontramos ningún producto". So on a product page every offer row is an offer, cheapest first; on a
listing only the single card whose name holds every word of the lookup counts — a listing with several matches
names no product and gives none. The Spanish catalog is thin, so this is the "similar comparator" of the brief,
read once a UTC day.

Fixtures: ``Tests/etl/fixtures/price_watch_shopmania_product.html`` (the M705 page: two shops, one similar
product), ``price_watch_shopmania_listing.html`` (the first three cards of the ``logitech`` listing),
``price_watch_shopmania_empty.html`` (the notice of an unknown term).
"""

from __future__ import annotations

import re
import unicodedata

from src.etl.price_watch.adapters.base import Adapter, Offer, search_url, text_of, tight_text_of
from src.etl.price_watch.common import to_amount
from src.models.price_watch import Condition

BASE = "https://www.shopmania.es"

_ROW = re.compile(r'<div class="offer-row">(.*?)<div class="offer-col offer-col-btn">', re.S)  # a shop's offer, up to its button
_HEADING = re.compile(r'<h1 class="prod-page-title">(.*?)</h1>', re.S)
_PAGE_URL = re.compile(r'data-url="(https://www\.shopmania\.es/[^"?]+/p-[^"?]+)')  # the page's own sorting links name it
_LOGO = re.compile(r'<img class="offer-site-img[^"]*"[^>]*\salt="([^"]*)"')
_SHOP_TEXT = re.compile(r'<span class="offer-site-text[^"]*"[^>]*>(.*?)</span>', re.S)
_NAME = re.compile(r'<span class="offer-name[^"]*">(.*?)</span>', re.S)
_PRICE = re.compile(r'<div class="offer-price">(.*?)</div>', re.S)
_STOCK = re.compile(r'<div class="offer-availability">(.*?)</div>', re.S)
_ITEM = re.compile(r'<li class="prod-item"[^>]*>(.*?)</li>', re.S)
_CARD_NAME = re.compile(r'<a class="prod-item-name" href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_CARD_PRICE = re.compile(r'<span class="prod-price">(.*?)</span>', re.S)
_OFFERS = re.compile(r'<span class="prod-offers">(.*?)</span>', re.S)
_RESULTS = 'id="main-shopping-results"'  # the container of what a search found, also when it found nothing

AMBIGUOUS = "Varios productos coinciden en ShopMania: afina la búsqueda"


def fold(text: str) -> str:
    """A text to compare: lowercase, without accents."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()


class ShopManiaAdapter(Adapter):
    """A product page gives one offer per shop; a listing gives one only when a single card is the product."""

    key = "shopmania"
    label = "ShopMania"
    nothing = "Sin resultados en ShopMania"

    def url_for(self, lookup: str) -> str:
        return search_url(f"{BASE}/shopping?q=", lookup)

    def recognizes(self, page: str) -> bool:
        """A product page carries its offer rows and its title, a listing its cards, and a search without results the container of the
        results. Another page — a block page or a consent wall served with 200 — carries none of them and says nothing about the product."""
        return bool(_ROW.search(page) or _HEADING.search(page) or _ITEM.search(page) or _RESULTS in page)

    def offers(self, page: str, lookup: str, condition: Condition) -> list[Offer]:
        if condition == "used":
            return []
        rows = _ROW.findall(page)
        return self._shops(page, rows) if rows else self._listing(page, lookup)

    def nothing_message(self, page: str, lookup: str) -> str:
        if not _ROW.search(page) and len(self._matching_cards(page, lookup)) > 1:
            return AMBIGUOUS
        return self.nothing

    def _shops(self, page: str, rows: list[str]) -> list[Offer]:
        heading = _HEADING.search(page)
        title = text_of(heading.group(1)) if heading else None
        url = _PAGE_URL.search(page)
        offers = []
        for row in rows:
            price = _PRICE.search(row)
            amount = to_amount(tight_text_of(price.group(1))) if price else None
            if amount is None or amount <= 0:
                continue
            logo, shop_text, stock, name = _LOGO.search(row), _SHOP_TEXT.search(row), _STOCK.search(row), _NAME.search(row)
            shop = logo.group(1) if logo else text_of(shop_text.group(1)) if shop_text else ""
            availability = text_of(re.sub(r"<svg.*?</svg>", "", stock.group(1))) if stock else ""
            offers.append(
                Offer(price=amount, detail=" · ".join(part for part in (shop, availability) if part), title=text_of(name.group(1)) if name else title, url=url.group(1) if url else None, currency="EUR")
            )
        return sorted(offers, key=lambda offer: offer.price)

    def _matching_cards(self, page: str, lookup: str) -> list[tuple[str, str, str]]:
        """The cards of a listing whose name holds every word of ``lookup``: ``(title, url, card markup)``."""
        words = [] if lookup.startswith("http") else fold(lookup).split()
        cards = []
        for item in _ITEM.finditer(page):
            card = item.group(1)
            name = _CARD_NAME.search(card)
            if name is None or _CARD_PRICE.search(card) is None:
                continue
            title = text_of(name.group(2))
            if all(word in fold(title) for word in words):
                cards.append((title, name.group(1), card))
        return cards

    def _listing(self, page: str, lookup: str) -> list[Offer]:
        cards = self._matching_cards(page, lookup)
        if len(cards) != 1:
            return []
        title, url, card = cards[0]
        price = _CARD_PRICE.search(card)
        amount = to_amount(tight_text_of(price.group(1))) if price else None
        if amount is None or amount <= 0:
            return []
        count = _OFFERS.search(card)
        return [Offer(price=amount, detail=text_of(count.group(1)) if count else "", title=title, url=url, currency="EUR")]


ADAPTER = ShopManiaAdapter()
