"""The records of the game price trackers: a key-shop deal, and the exchange rate the eShop JP prices use.

The trackers under ``src/etl/games/`` write plain dictionaries, one per deal, and the dashboard reads them
without a model. Two things have one anyway. ``ExchangeRate`` is kept by a tracker and read back on the next
run, so what the rate API answers and what the last run left on disk come out as the same validated thing.
``KeyShopDeal`` is the shape every key-shop source writes (Instant Gaming, Fanatical, IsThereAnyDeal): a
record is validated against it as it is built, so the Key Shops subtab reads any of their files as one table.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from pydantic import Field, field_validator, model_validator

from src.models.base import BaseModel


class ExchangeRate(BaseModel):
    """How many ``quote`` one ``base`` is worth on one day, as its publisher stated it."""

    base: str = Field(description="ISO 4217 code of the currency converted (JPY)")
    quote: str = Field(description="ISO 4217 code of the currency converted to (EUR)")
    rate: float = Field(gt=0, allow_inf_nan=False, description="One unit of ``base`` in ``quote``")
    date: str = Field(description="The day of the rate, YYYY-MM-DD: the working day it was published for")
    source: str = Field(description="Who publishes it (ecb)")
    fetched_at: str = Field(description="When Watchtower read it, ISO 8601 with its UTC offset")

    @field_validator("base", "quote")
    @classmethod
    def _is_a_currency_code(cls, value: str) -> str:
        """Three capital letters: what an ISO 4217 code looks like."""
        if not re.fullmatch(r"[A-Z]{3}", value):
            raise ValueError(f"not an ISO 4217 currency code: {value}")
        return value

    @field_validator("date")
    @classmethod
    def _is_a_calendar_day(cls, value: str) -> str:
        """A real day written YYYY-MM-DD; Python also accepts ``20261127``, the dashboard does not."""
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError(f"not a day written YYYY-MM-DD: {value}")
        date.fromisoformat(value)  # ValueError on the 30th of February
        return value

    @field_validator("fetched_at")
    @classmethod
    def _is_a_moment(cls, value: str) -> str:
        """An ISO 8601 moment with its offset: a rate read at six is not one read at six somewhere else."""
        if datetime.fromisoformat(value).tzinfo is None:
            raise ValueError(f"the moment has no UTC offset: {value}")
        return value

    @model_validator(mode="after")
    def _two_currencies_and_the_day_before_the_reading(self) -> ExchangeRate:
        """A rate converts between two currencies, and cannot be dated after the moment it was read."""
        if self.base == self.quote:
            raise ValueError("a rate converts between two different currencies")
        if self.date > self.fetched_at[:10]:
            raise ValueError(f"the rate is dated {self.date}, after it was read ({self.fetched_at})")
        return self


class KeyShopDeal(BaseModel):
    """One discount at a shop that sells keys: the shape every key-shop source writes.

    Nothing in it tells what the lowest price of a game has ever been. This repository keeps no price history,
    so no tracker records a "historic low" label and the dashboard shows none.
    """

    deal_id: str = Field(description="The shop and the id it gives the deal, as ``<shop>:<id>``")
    title: str = Field(min_length=1, description="The game, DLC or bundle, as the shop names it")
    shop: str = Field(description="The shop as a reader knows it: Instant Gaming, Fanatical, Steam...")
    deal_type: str = Field(description="What kind of deal: daily_deal, trending_deal, best_price")
    platform: str = Field(description="What it runs on: PC, Nintendo eShop, Unknown...")
    store: str | None = Field(default=None, description="Where the key redeems: Steam, EA App...")
    region: str | None = Field(default=None, description="The region the key is sold for; None when the source does not say")
    region_scope: str = Field(description="spain, europe, global, other or unknown: a Spanish account redeems the first three")
    base_price: float = Field(gt=0, description="The regular price, the price the discount is computed from")
    sale_price: float = Field(gt=0, description="The price of the deal")
    currency: str = Field(description="ISO 4217 code of both prices")
    discount_pct: int = Field(ge=0, le=100, description="Percent off, computed from the two prices and rounded half up")
    source_discount_label: str | None = Field(default=None, description="The discount as the source labels it, kept beside the computed one")
    sale_end: str | None = Field(default=None, description="When the source stops honouring the price, as the source states it")
    in_stock: bool = Field(description="Whether the source offers it for sale")
    url: str = Field(min_length=1, description="The page of the deal, the source's own link")

    @field_validator("currency")
    @classmethod
    def _is_a_currency_code(cls, value: str) -> str:
        """Three capital letters: what an ISO 4217 code looks like."""
        if not re.fullmatch(r"[A-Z]{3}", value):
            raise ValueError(f"not an ISO 4217 currency code: {value}")
        return value

    @model_validator(mode="after")
    def _sold_below_its_base_price(self) -> KeyShopDeal:
        """A deal is sold below its base price, whatever the source rounds its own discount to."""
        if self.sale_price >= self.base_price:
            raise ValueError(f"not a deal: {self.sale_price} is not below the base price {self.base_price}")
        return self
