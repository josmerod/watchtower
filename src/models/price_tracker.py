"""The records of the game price trackers: the exchange rate the eShop JP prices are converted with.

The trackers under ``src/etl/games/`` write plain dictionaries, one per deal, and the dashboard reads them
without a model. ``ExchangeRate`` is the one fact a tracker keeps on its own and reads back on the next run,
so it has a model: what the rate API answers and what the last run left on disk come out as the same
validated thing.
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
