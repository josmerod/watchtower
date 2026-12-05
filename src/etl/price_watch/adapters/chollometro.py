"""Chollometro: the search page, ``https://www.chollometro.com/search?q=<term>``.

Investigated live on 2026-12-01 with the tool's User-Agent, one polite request per route. ``/rss/search?q=`` answers
404 (there is no feed of a search); ``/rss`` is the feed of the newest deals — a price, no temperature, and every
deal of the site rather than of a search; ``/search?q=<term>`` answers 200 with the deals of the search as JSON
inside the ``data-vue3`` attribute of each ``article``: price, temperature, merchant, title slug, expiry. One
request is enough, so the page is read on every cycle (``state.EVERY_CYCLE``): its deals last hours.

A search without results answers 200 too (seen on 2026-12-05): the same page, an empty list container and, before
it, ``#threadListingEmptyPortal``. The container then holds the widget «Los chollos más votados de hoy» — the
hottest deals of the whole site, in ``div`` cards whose ``data-vue3`` records have the shape of a search result.
A result is an ``article``: only what sits inside one is read, and a search without results gives no offer.

Fixtures: ``Tests/etl/fixtures/price_watch_chollometro_search.html`` (five results, three of them expired or gone),
``price_watch_chollometro_empty.html`` (a search without results and the widget, its four records shortened).
"""

from __future__ import annotations

import re
from typing import Any

from src.etl.price_watch.adapters.base import Adapter, Offer, json_block, search_url
from src.etl.price_watch.common import to_amount
from src.models.price_watch import Condition

BASE = "https://www.chollometro.com"

# A deal of the search is an ``article`` (``id="thread_<id>"``) that holds its record: a ``ThreadMainListItem`` JSON in a
# ``data-vue3`` attribute. The attribute is single-quoted on the wire and its JSON holds no apostrophe (it comes as
# &#039;), so the value runs to the next single quote. Read outside the articles, the records of the widget of a search
# without results would pass for offers of the search.
_ARTICLE = re.compile(r"<article\b[^>]*>(.*?)</article>", re.S)
_RECORD = re.compile(r"data-vue3='(\{\s*\"name\"\s*:\s*\"ThreadMainListItem[^']*)'", re.S)
_SEARCH_PAGE = re.compile(r"<html\b[^>]*\bdata-page=\"search\"")
_EMPTY_SEARCH = 'id="threadListingEmptyPortal"'  # what a search without results carries before its list container


def _thread(raw: str) -> dict[str, Any] | None:
    """The deal record of one ``data-vue3`` block; None when the block holds none."""
    data = json_block(raw)
    thread = data.get("props", {}).get("thread") if isinstance(data, dict) else None
    return thread if isinstance(thread, dict) else None


def _detail(thread: dict[str, Any]) -> str:
    """``309,57° · Amazon``: the temperature as the site writes it, then the merchant when the deal names one."""
    parts = []
    temperature = thread.get("temperature")
    if isinstance(temperature, (int, float)) and not isinstance(temperature, bool):
        parts.append(f"{temperature:.2f}".rstrip("0").rstrip(".").replace(".", ",") + "°")
    merchant = thread.get("merchant")
    if isinstance(merchant, dict) and merchant.get("merchantName"):
        parts.append(str(merchant["merchantName"]))
    return " · ".join(parts)


class ChollometroAdapter(Adapter):
    """The active deals of a search, cheapest first. A deals site sells new: nothing for a product wanted used."""

    key = "chollometro"
    label = "Chollometro"
    nothing = "Sin chollos activos"

    def url_for(self, lookup: str) -> str:
        return search_url(f"{BASE}/search?q=", lookup)

    def recognizes(self, page: str) -> bool:
        """The search page: its root says ``search``. When its deal records all lie outside the articles (the widget), the page has to
        say that the search is empty: records where no result sits, and no empty search, is a markup this adapter does not know."""
        if not _SEARCH_PAGE.search(page):
            return False
        outside = _RECORD.search(_ARTICLE.sub("", page))
        return outside is None or _EMPTY_SEARCH in page

    def offers(self, page: str, lookup: str, condition: Condition) -> list[Offer]:
        if condition == "used":
            return []
        offers = []
        for article in _ARTICLE.finditer(page):
            for match in _RECORD.finditer(article.group(1)):
                thread = _thread(match.group(1))
                if thread is None or thread.get("isExpired") or thread.get("isGone") or thread.get("status", "Activated") != "Activated":
                    continue
                price = to_amount(thread.get("price"))
                if price is None or price <= 0 or not thread.get("titleSlug") or not thread.get("threadId"):
                    continue
                offers.append(Offer(price=price, detail=_detail(thread), title=str(thread.get("title") or ""), url=f"{BASE}/ofertas/{thread['titleSlug']}-{thread['threadId']}"))
        return sorted(offers, key=lambda offer: offer.price)


ADAPTER = ChollometroAdapter()
