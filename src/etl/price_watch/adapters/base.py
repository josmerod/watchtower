"""What a platform adapter of the price watch looks like.

An adapter turns what a site answers to one anonymous request into :class:`Offer` objects. It keeps no state, writes
no file and never retries: ``src.etl.price_watch/common.fetch`` gets the page and the adapter reads it. Each adapter
module states the route it reads and what the live investigation saw; its fixture under ``Tests/etl/fixtures/`` is
a trim of that answer.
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
    """A platform: the address of a lookup, and the offers of the page at that address."""

    key: str  # what the products list says: amazon, chollometro, shopmania
    label: str  # what the tab and the alerts say
    nothing: str  # what the row says when the page held no offer

    @abstractmethod
    def url_for(self, lookup: str) -> str:
        """The address to read for ``lookup``: an ASIN, a search term or the address of a saved search."""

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
