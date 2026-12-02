"""The records of the price watch (T-145): a product of the user's list, and a row of its snapshot.

The user writes the list under ``data/price_watch/products.json`` (outside the repository; ``src/etl/price_watch/
products.example.json`` documents its shape) and the ETL validates it with :class:`WatchProduct`. The ETL writes
one :class:`PriceRow` per product and platform into ``data/price_watch/price_watch_latest.json``, which is what
the «Precios» tab reads. A history line under ``data/price_watch/history/<product id>.json`` is a dictionary
with the ``date``, ``platform``, ``price`` and ``currency`` of one reading.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any

from pydantic import Field, field_validator, model_validator

from src.models.base import BaseModel

CONDITIONS = ("new", "used", "either")  # what a product's entry accepts as ``condition``

_ID_PATTERN = re.compile(r"[a-z][a-z0-9-]{0,63}")  # a letter first: a slug of digits and hyphens would look like a date to the retention


class Condition(StrEnum):
    """Whether a new offer, a used one or either counts for a product."""

    NEW = "new"
    USED = "used"
    EITHER = "either"


class WatchProduct(BaseModel):
    """One product of the user's list.

    ``id`` names its history file (``history/<id>.json``), so it is a slug the user picks: a lowercase letter
    first, then lowercase letters, digits and hyphens. ``platforms`` maps a platform key (``amazon``,
    ``chollometro``, ``shopmania``) to what to look for there: an ASIN for Amazon, a search term or the address
    of a saved search for the others.
    """

    id: str = Field(description="Slug naming the history file: lowercase letters, digits and hyphens")
    name: str = Field(min_length=1, description="The product as the user names it")
    condition: Condition = Field(default=Condition.EITHER, description="new, used or either: which offers count")
    target_price: float = Field(gt=0, allow_inf_nan=False, description="The price the user waits for")
    currency: str = Field(description="ISO 4217 code of the target and of the prices compared with it")
    platforms: dict[str, str] = Field(min_length=1, description="Platform key to the ASIN, the search term or the address to read")
    url: str | None = Field(default=None, description="The product's own page, to open it from the tab")

    @field_validator("id")
    @classmethod
    def _is_a_slug(cls, value: str) -> str:
        """A lowercase letter, then letters, digits and hyphens, 64 at most: the name of a file."""
        if not _ID_PATTERN.fullmatch(value):
            raise ValueError(f"not a slug (a lowercase letter, then letters, digits and hyphens, 64 at most): {value}")
        return value

    @field_validator("currency")
    @classmethod
    def _is_a_currency_code(cls, value: str) -> str:
        """Three capital letters: what an ISO 4217 code looks like."""
        if not re.fullmatch(r"[A-Z]{3}", value):
            raise ValueError(f"not an ISO 4217 currency code: {value}")
        return value

    @field_validator("platforms")
    @classmethod
    def _every_lookup_says_something(cls, value: dict[str, str]) -> dict[str, str]:
        """A platform mapped to an empty string would be read every day for nothing."""
        if any(not lookup.strip() for lookup in value.values()):
            raise ValueError("every platform needs an ASIN, a search term or an address")
        return {key: lookup.strip() for key, lookup in value.items()}


class PriceRow(BaseModel):
    """What the last reading of one product on one platform said: a row of the snapshot the tab shows.

    ``price`` is None when the platform answered and had no offer (a search with no active deal, an ASIN camel
    does not track). ``previous_price`` is that of the reading before, ``lowest_ever`` the smallest price seen
    since the product is watched, or the one the platform publishes when it does (camel's "Lowest Ever").
    """

    product_id: str = Field(description="The ``id`` of the product in the user's list")
    name: str = Field(description="The product as the user names it")
    condition: Condition = Field(description="new, used or either")
    target_price: float = Field(gt=0, description="The price the user waits for")
    currency: str = Field(description="ISO 4217 code of the prices")
    platform: str = Field(description="The platform key: amazon, chollometro, shopmania")
    platform_label: str = Field(description="What the tab and the alerts call the platform")
    price: float | None = Field(default=None, gt=0, allow_inf_nan=False, description="The best price of the reading; None without an offer")
    previous_price: float | None = Field(default=None, gt=0, description="The price of the reading before this one")
    lowest_ever: float | None = Field(default=None, gt=0, description="The smallest price seen since the product is watched")
    date: str = Field(description="The day of the reading, YYYY-MM-DD")
    checked_at: str = Field(description="When the reading happened, ISO 8601 with its UTC offset")
    url: str | None = Field(default=None, description="The offer's link, or the search the price was read from")
    title: str | None = Field(default=None, description="The offer as the platform names it")
    under_target: bool = Field(description="Whether the price is at or below the target; False without a price")
    source_lowest: float | None = Field(default=None, gt=0, description="The lowest the platform itself reports (camel), when it does")
    detail: str | None = Field(default=None, description="A few words on the reading: the temperature, the price type, why there is no price")

    @field_validator("date")
    @classmethod
    def _is_a_calendar_day(cls, value: str) -> str:
        """A real day written YYYY-MM-DD."""
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError(f"not a day written YYYY-MM-DD: {value}")
        return value


def rows_by_product(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The rows of a snapshot grouped by product, in the order they appear."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row.get("product_id")), []).append(row)
    return grouped


def best_offer(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The row with the smallest price among ``rows``; None when none has a price."""
    priced = [row for row in rows if isinstance(row.get("price"), (int, float))]
    return min(priced, key=lambda row: float(row["price"])) if priced else None
