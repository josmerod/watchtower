"""Amazon's prices through camelcamelcamel: ``https://es.camelcamelcamel.com/product/<ASIN>``.

Investigated live on 2026-12-01 with the tool's User-Agent, one polite request per route. The search
(``/search?sq=``, and the ``es.`` subdomain too) sits behind Cloudflare — 403, "Just a moment..." — and
``/product/<ASIN>/feed`` answers 404: there is no feed. The product page of an ASIN camel tracks answers 200 to
the plain request: a table with Lowest Ever, Highest Ever, Current (dated) and Average for each price type
(Amazon, third party new, third party used), the canonical link and the title; the chart is an ``<img>`` without
numbers. An ASIN camel does not track redirects to the home page, where there is no table. So the lookup is an
ASIN, the page is read once a UTC day (prices there move daily, not hourly) and an unknown ASIN costs a request
that is a reading refused: the home page is not the product page, so the ETL reports it instead of reading no price
in it, and a wrong ASIN in the list is seen on the first run.

Fixtures: ``Tests/etl/fixtures/price_watch_camel_product_us.html``, ``price_watch_camel_product_es.html`` (the
same ASIN on the Spanish site, in euros), ``price_watch_camel_home.html`` (what an unknown ASIN lands on).
"""

from __future__ import annotations

import re

from src.etl.price_watch.adapters.base import Adapter, Offer, text_of
from src.etl.price_watch.common import to_amount
from src.models.price_watch import Condition

BASE = "https://es.camelcamelcamel.com/product/"

_ROW = re.compile(r'<tr class="pt (?:amazon|new|used)[^"]*" data-field="(amazon|new|used)">(.*?)</tr>', re.S)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_AMOUNT = re.compile(r"\d[\d.,]*")  # the number; the symbol may come before or after it
_SYMBOL = re.compile(r"[€$£]")
_DATE = re.compile(r"\(([A-Z][a-z]{2}) (\d{1,2}), (\d{4})\)")
_CANONICAL = re.compile(r'<link rel="canonical" href="([^"]+)"')
_TITLE = re.compile(r"<title>(.*?)</title>", re.S)

_MONTHS = {name: number for number, name in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], start=1)}
_SYMBOLS = {"€": "EUR", "$": "USD", "£": "GBP"}
# Price type -> (the label the tab shows, new or used)
_TYPES = {"amazon": ("Amazon", "new"), "new": ("Terceros (nuevo)", "new"), "used": ("Terceros (usado)", "used")}


def _cell(html: str) -> tuple[float | None, str | None, str | None]:
    """A cell's amount, currency code and day; ``$25.59 (Nov 30, 2026)`` and ``29,99€`` read alike, ``-`` is none."""
    text = text_of(html)
    amount = _AMOUNT.search(text)
    price = to_amount(amount.group(0)) if amount else None
    symbol = _SYMBOL.search(text)
    currency = _SYMBOLS[symbol.group(0)] if symbol else None
    seen = None
    date = _DATE.search(text)
    if date and date.group(1) in _MONTHS:
        seen = f"{int(date.group(3)):04d}-{_MONTHS[date.group(1)]:02d}-{int(date.group(2)):02d}"
    return price, currency, seen


class CamelCamelCamelAdapter(Adapter):
    """One offer per price type with a current price, in the table's order: Amazon, third party new, third party used."""

    key = "amazon"
    label = "Amazon (camelcamelcamel)"
    nothing = "Sin precios en camelcamelcamel"

    def url_for(self, lookup: str) -> str:
        return f"{BASE}{lookup.strip().upper()}"

    def recognizes(self, page: str) -> bool:
        """The product page of a tracked ASIN carries the table of its price types, prices or dashes. The home page, where an ASIN camel
        does not track lands, carries none, and neither does a block page served with 200."""
        return _ROW.search(page) is not None

    def offers(self, page: str, lookup: str, condition: Condition) -> list[Offer]:
        title_match = _TITLE.search(page)
        title = text_of(title_match.group(1)).split("|")[0].strip() if title_match else None
        canonical = _CANONICAL.search(page)
        url = canonical.group(1) if canonical else self.url_for(lookup)
        offers = []
        for row in _ROW.finditer(page):
            label, offer_condition = _TYPES[row.group(1)]
            if condition != "either" and condition != offer_condition:
                continue
            cells = [_cell(cell) for cell in _CELL.findall(row.group(2))][1:]  # the first cell is the label
            if len(cells) < 3:
                continue
            (lowest, _, _), (_, _, _), (current, currency, seen) = cells[0], cells[1], cells[2]
            if current is None or current <= 0:
                continue
            offers.append(Offer(price=current, detail=label, title=title, url=url, condition=offer_condition, currency=currency, source_lowest=lowest, seen=seen))
        return offers


ADAPTER = CamelCamelCamelAdapter()
