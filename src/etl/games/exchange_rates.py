"""The exchange rate the eShop JP prices are converted with: one reference rate per run, kept on disk.

The rate is the European Central Bank reference rate, published once per working day around 16:00 CET. It is
read through Frankfurter (``https://frankfurter.dev``), a free API without a key that mirrors the ECB data: one
request per run, nothing retried, as the trackers read their sites. The address this was specified with,
``api.frankfurter.app/latest?from=JPY&to=EUR``, answers a redirect to ``api.frankfurter.dev`` today; the v2
address of the ECB provider is what is read here, and both documented answer shapes are parsed.

The last good rate is kept in ``data/games/eshop_jp_exchange_rate.json``. When the API refuses or does not
answer, the run converts with the rate kept on an earlier one and every record carries its day, so the dashboard
can say how old the rate is. Until a rate has been read once, the prices stay in yen.
"""

from __future__ import annotations

import json
import os
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from src.etl.games.games_tracker_common import SourceError, fetch_page, logger, tracker_paths
from src.exceptions.base import error_text
from src.models.price_tracker import ExchangeRate

BASE = "JPY"
QUOTE = "EUR"
SOURCE = "ecb"  # who publishes the number; Frankfurter only relays it
RATE_URL = "https://api.frankfurter.dev/v2/providers/ecb/rate/jpy/eur"
RATE_NAME = "eshop_jp_exchange_rate"  # data/games/<name>.json, beside the records it converts


def parse_rate(payload: Any, fetched_at: str) -> ExchangeRate:
    """The answer of the rate API as one rate; ValueError when it is not one.

    Both shapes Frankfurter documents are read: ``{"date", "base", "quote", "rate"}`` (v2, one rate per
    address) and ``{"amount", "base", "date", "rates": {"EUR": ...}}`` (v1, ``/latest?from=JPY&to=EUR``).
    """
    if not isinstance(payload, dict):
        raise ValueError(f"not an object ({type(payload).__name__})")
    try:
        if "rates" in payload:
            quoted = payload["rates"].get(QUOTE) if isinstance(payload["rates"], dict) else None
            rate = quoted / payload["amount"] if quoted is not None else None
        else:
            rate = payload.get("rate")
    except (KeyError, TypeError, ZeroDivisionError):
        rate = None
    return ExchangeRate.model_validate({"base": payload.get("base"), "quote": QUOTE, "rate": rate, "date": payload.get("date"), "source": SOURCE, "fetched_at": fetched_at})


def rate_path() -> str:
    """Where the last good rate is kept."""
    return tracker_paths(RATE_NAME)[0]


def load_rate() -> ExchangeRate | None:
    """The last good rate a run kept; None when there is none or it cannot be read."""
    try:
        with open(rate_path(), encoding="utf-8") as handle:
            return ExchangeRate.model_validate(json.load(handle))
    except (OSError, ValueError):
        return None


def save_rate(rate: ExchangeRate) -> bool:
    """Keep *rate* for a run the API does not answer; False when it could not be written.

    Replaced in one step, as the trackers replace their files: a failed write leaves the previous rate whole.
    """
    path = rate_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(f"{path}.partial", "w", encoding="utf-8") as handle:
            json.dump(rate.model_dump(), handle, indent=2)
        os.replace(f"{path}.partial", path)
    except OSError as e:
        logger.warning(f"exchange rate: could not be kept on disk ({type(e).__name__})")
        return False
    return True


def current_rate(now_iso: str) -> ExchangeRate | None:
    """The rate of this run: the one the API answers now, else the last good one kept, else None.

    A run converts with the rate kept on an earlier one when the API is down, and the records say which day
    that rate is from. Only a run that never saw a rate leaves the prices in yen.
    """
    try:
        rate = parse_rate(json.loads(fetch_page(RATE_URL, pause=0)), now_iso)
    except (SourceError, ValueError) as e:
        # An error of the source is built with the address of the API: error_text gives its class and what happened once the
        # address is cut, and the warnings below say that (T-410)
        reason = error_text(e) if isinstance(e, SourceError) else f"unexpected answer ({type(e).__name__})"
        kept = load_rate()
        if kept is None:
            logger.warning(f"exchange rate: {reason}, and no rate kept on disk: prices stay in yen")
        else:
            logger.warning(f"exchange rate: {reason}; converting with the {SOURCE} rate of {kept.date} kept on disk")
        return kept
    save_rate(rate)
    logger.info(f"exchange rate: {SOURCE} reference rate of {rate.date}, 1 {BASE} = {rate.rate} {QUOTE}")
    return rate


def to_eur(amount: float | None, rate: ExchangeRate) -> float | None:
    """An amount in yen as euros to the cent, rounded half up as the discounts are; None without an amount.

    In exact decimal arithmetic: 1.5 yen at 0.01 is 0.015 euro, 0.02 on paper and 0.01 in floating point.
    """
    if amount is None:
        return None
    euros = Decimal(str(amount)) * Decimal(repr(rate.rate))
    return float(euros.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
