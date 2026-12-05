"""What a platform adapter of the price watch looks like.

An adapter turns what a site answers to one anonymous request into :class:`Offer` objects. It keeps no state, writes
no file and never retries: ``src.etl.price_watch.common.fetch`` gets the page and the adapter reads it. An adapter also
says whether a page is one it reads (:meth:`Adapter.recognizes`): a 200 that holds another page is a reading refused,
not an answer without an offer. Each adapter module states the route it reads and what the live investigation saw; its
fixture under ``Tests/etl/fixtures/`` is a trim of that answer.
"""

from __future__ import annotations

import html
import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote_plus

from src.models.price_watch import Condition


@dataclass(frozen=True)
class Offer:
    """One offer read on a platform."""

    price: float
    detail: str  # a few words: the temperature and the merchant, the price type, the number of shops
    title: str | None = None  # the offer as the platform names it
    url: str | None = None  # the offer's own address
    condition: str = "new"  # new or used
    currency: str | None = None  # ISO 4217 code when the page says it; None when the adapter cannot tell
    source_lowest: float | None = None  # the lowest the platform itself publishes, when it does
    seen: str | None = None  # the day the platform dates the price, YYYY-MM-DD, when it does


class Adapter(ABC):
    """A platform: the address of a lookup, whether a page is the one it reads, and the offers of that page.

    ``offers`` stays a pure read of the page it is given. Whether the page is one the adapter reads at all is
    :meth:`recognizes`, which the ETL asks before reading an answer.
    """

    key: str  # what the products list says: amazon, chollometro, shopmania
    label: str  # what the tab and the alerts say
    nothing: str  # what the row says when the page held no offer

    @abstractmethod
    def url_for(self, lookup: str) -> str:
        """The address to read for ``lookup``: an ASIN, a search term or the address of a saved search."""

    @abstractmethod
    def recognizes(self, page: str) -> bool:
        """Whether ``page`` is a page this adapter reads — the search of a deals site, the product of a tracked ASIN, a ShopMania
        result — even one without an offer. A 200 that holds something else (a block page, a consent wall, a home page) is not an
        answer: the ETL reports the reading as refused instead of reading no offer in it."""

    @abstractmethod
    def offers(self, page: str, lookup: str, condition: Condition) -> list[Offer]:
        """The offers of ``page`` that count for ``condition``, in the order the adapter ranks them."""

    def nothing_message(self, page: str, lookup: str) -> str:
        """What the row says when :meth:`offers` gave nothing for ``page``: ``nothing``, unless the adapter can say more."""
        return self.nothing


def text_of(fragment: str) -> str:
    """The text of an HTML fragment: tags dropped, entities read, runs of space collapsed."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def tight_text_of(fragment: str) -> str:
    """Like :func:`text_of` but a tag separates nothing: ``99,<sup>05</sup>`` is ``99,05``, one number."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", fragment))).strip()


def search_url(base: str, term: str) -> str:
    """``base`` with ``term`` as its query, unless ``term`` already is an address the user saved."""
    return term if term.startswith("http") else f"{base}{quote_plus(term)}"


def json_block(raw: str) -> Any:
    """The JSON held in an attribute's value, entities read; None when it is none."""
    try:
        return json.loads(html.unescape(raw))
    except ValueError:
        return None
