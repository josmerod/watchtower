"""The price watch ETL (T-145): the price of the user's products on each platform, once a day.

The user's list lives outside the repository, in ``data/price_watch/products.json`` (gitignored; its shape is in
``src/etl/price_watch/products.example.json``). Without it the run skips with one line and writes nothing; with a
list it reads every product on every platform the list names, through the adapters of ``adapters/`` — Chollometro
on every cycle, the others once a UTC day (``state.py``) — and writes:

* ``history/<product id>.json`` — the lowest price per day and platform, append-only, kept when the product leaves
  the list (``history.py``);
* ``price_watch_latest.json`` — the snapshot the «Precios» tab reads, one row per product and platform with the
  previous price, the lowest ever and whether it is under the target;
* ``etl_state.json`` — when every product and platform was last read.

A platform that answers 403 or 429 is not asked again in the run: the readings still due on it are not made, their
previous rows stay in the snapshot and the platform is asked again the next UTC day, not next cycle. Any other
refusal (a 404 of one address, a 5xx, no answer) is one reading, and the rest of the platform is read as usual.
Every reading refused or not made is reported, the summary line of the run counts both, and the run exits 1 — the
orchestrator logs it.
A 200 that is not the page the adapter reads — a block page, a consent wall, a home page — is a reading refused as
well (``Adapter.recognizes``): an empty answer is the site's own page without an offer, nothing else, so a price
never becomes None because a wall came back.
Products under their target get one alert rule each in ``data/alerts/rules.json`` (``rules_store.sync_price_rules``),
which the Notifications tab shows; the rule is resolved when the price goes back above.

Run it through ``.agents/skills/etl-pipeline/scripts/run_etl_temp_root.py``; it never writes the list.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from src.alerts.rules_store import sync_price_rules
from src.etl.price_watch import common, history, state
from src.etl.price_watch.adapters import ADAPTERS
from src.etl.price_watch.adapters.base import Adapter, Offer
from src.etl.price_watch.common import SourceError, logger
from src.models.price_watch import PriceRow, WatchProduct

Fetcher = Callable[..., str]
fetch: Fetcher = common.fetch  # module-level so a test swaps it
PRODUCTS_FILE = "data/price_watch/products.json"
REFUSAL_STATUSES = frozenset({403, 429})  # what a platform answers when it does not want to be asked again: blocked, too many requests


class ProductsError(ValueError):
    """The products file exists and cannot be read as a list of products."""


def load_products(path: Path) -> list[WatchProduct]:
    """The products of the user's list; an entry that does not validate is skipped with a warning.

    Raises:
        ProductsError: The file is not JSON or holds no list of products.
    """
    try:
        payload = common.read_json(path)
    except ValueError as exc:
        raise ProductsError(str(exc)) from exc
    entries = payload.get("products") if isinstance(payload, dict) else payload
    if not isinstance(entries, list):
        raise ProductsError(f'{path}: the file holds no list of products (it should be {{"products": [...]}})')
    products: list[WatchProduct] = []
    for position, entry in enumerate(entries, start=1):
        try:
            products.append(WatchProduct.model_validate(entry))
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(part) for part in first.get("loc", ()))
            named = entry.get("id") if isinstance(entry, dict) else None
            logger.warning(f"Entry {position} of the products list{f' ({named})' if named else ''} is not a valid entry and is skipped: {where}: {first.get('msg')}")
    return products


@dataclass
class CycleResult:
    """What one run did."""

    rows: list[dict[str, Any]] = field(default_factory=list)  # the snapshot's rows: the current list only
    asked: int = 0  # requests made
    answered: int = 0  # pages read
    refused: list[str] = field(default_factory=list)  # "<product id>/<platform>" of every refused reading
    skipped: list[str] = field(default_factory=list)  # the readings not asked: their platform had answered 403 or 429 earlier in the run
    written: bool = False  # whether the snapshot was written
    failed: bool = False  # whether a reading was refused or not asked because its platform refused
    alert_counts: dict[str, int] = field(default_factory=dict)


def history_file(data_dir: Path, product_id: str) -> Path:
    """``history/<product id>.json`` under ``data_dir``."""
    return data_dir / common.HISTORY_DIR_NAME / f"{product_id}.json"


def previous_rows(data_dir: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """The rows of the last snapshot, by product and platform."""
    snapshot = common.read_json(data_dir / common.SNAPSHOT_FILE_NAME)
    rows = snapshot.get("rows") if isinstance(snapshot, dict) else None
    return {(str(row.get("product_id")), str(row.get("platform"))): row for row in rows or [] if isinstance(row, dict)}


def _detail(offer: Offer) -> str:
    """The offer's own words, then the day the platform dates its price when it does."""
    return f"{offer.detail} · visto {offer.seen}" if offer.seen else offer.detail


def read_product(product: WatchProduct, platform: str, adapter: Adapter, page: str, lookup: str, readings_file: Path, readings: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """One row: the best offer of ``page`` for the product's condition and currency, against its history and target."""
    offers = adapter.offers(page, lookup, product.condition)
    comparable = []
    for offer in offers:
        if offer.currency is None or offer.currency == product.currency:
            comparable.append(offer)
        else:
            logger.warning(f"{product.name}: {adapter.label} quotes {offer.price:g} {offer.currency} and the target is in {product.currency}; the offer is not compared")
    best = min(comparable, key=lambda offer: offer.price) if comparable else None

    before = history.previous_reading(readings, platform)
    day = now.date().isoformat()
    if best is not None:
        history.append_reading(readings_file, {"date": day, "platform": platform, "price": best.price, "currency": product.currency})
        readings = history.read_history(readings_file)
    lowest = history.lowest_price(readings, platform)
    if best is not None and best.source_lowest is not None:
        lowest = best.source_lowest if lowest is None else min(lowest, best.source_lowest)

    if best is not None:
        detail = _detail(best)
    elif offers:
        detail = f"En otra divisa ({offers[0].currency})"
    else:
        detail = adapter.nothing_message(page, lookup)
    return PriceRow(
        product_id=product.id,
        name=product.name,
        condition=product.condition,
        target_price=product.target_price,
        currency=product.currency,
        platform=platform,
        platform_label=adapter.label,
        price=best.price if best else None,
        previous_price=before["price"] if before else None,
        lowest_ever=lowest,
        date=day,
        checked_at=common.utc_now_iso(now),
        url=best.url if best and best.url else adapter.url_for(lookup),
        title=best.title if best else None,
        under_target=best is not None and best.price <= product.target_price,
        source_lowest=best.source_lowest if best else None,
        detail=detail,
    ).model_dump()


def run_cycle(products: list[WatchProduct], *, now: datetime, fetcher: Fetcher, data_dir: Path, rules_file: Path | None = None, adapters: dict[str, Adapter] | None = None) -> CycleResult:
    """Read what is due, write the snapshot and the state, and sync the alerts.

    Args:
        products: The products of the list.
        now: The moment of the run; what is due is decided against it.
        fetcher: ``(url) -> page``; ``common.fetch`` in production.
        data_dir: ``data/price_watch`` of the project root in production.
        rules_file: The shared alert store; None leaves the alerts alone.
        adapters: The platforms the list may name; the registry by default.
    """
    adapters = ADAPTERS if adapters is None else adapters
    result = CycleResult()
    checks = state.read_state(data_dir / common.STATE_FILE_NAME)
    carried = previous_rows(data_dir)
    refusing: set[str] = set()  # the platforms that answered 403 or 429 in this run

    for product in products:
        readings_file = history_file(data_dir, product.id)
        readings = history.read_history(readings_file)
        for platform, lookup in product.platforms.items():
            adapter = adapters.get(platform)
            if adapter is None:
                logger.warning(f"{product.name}: the platform {platform!r} is unknown (known: {', '.join(adapters)}); skipped")
                continue
            key = state.check_key(product.id, platform)
            last = carried.get((product.id, platform))
            if not state.is_due(platform, checks.get(key), now):
                if last:
                    result.rows.append(last)
                continue
            page: str | None
            if platform in refusing:
                page = None
                result.skipped.append(key)
                logger.warning(f"{product.name} on {adapter.label} ({key}) was not asked: {adapter.label} had refused earlier in this run; the previous data stays")
            else:
                result.asked += 1
                url = adapter.url_for(lookup)
                try:
                    page = fetcher(url)
                    if not adapter.recognizes(page):
                        raise common.SourceUnreadable(f"{url}: HTTP 200, but not the page the parser needs")
                except SourceError as exc:
                    page = None
                    result.refused.append(key)
                    logger.warning(f"{product.name} on {adapter.label} ({key}) was not read: {exc}; the previous data stays")
                    if exc.status in REFUSAL_STATUSES:
                        refusing.add(platform)
            if page is None:  # a reading not made: the previous row stays and the platform is asked again tomorrow, not next cycle
                if last:
                    result.rows.append(last)
                if platform not in state.EVERY_CYCLE:
                    checks = state.record(checks, product.id, platform, now)
                continue
            result.answered += 1
            result.rows.append(read_product(product, platform, adapter, page, lookup, readings_file, readings, now))
            readings = history.read_history(readings_file)
            checks = state.record(checks, product.id, platform, now)

    result.failed = bool(result.refused or result.skipped)
    if result.answered:
        common.write_json(data_dir / common.SNAPSHOT_FILE_NAME, {"generated_at": common.utc_now_iso(now), "products": len(products), "rows": result.rows})
        result.written = True
    if result.asked:
        state.write_state(data_dir / common.STATE_FILE_NAME, checks)
    if result.written and rules_file is not None:
        try:
            result.alert_counts = sync_price_rules(result.rows, rules_file=rules_file)
        except (OSError, ValueError) as exc:  # a broken alert store never breaks the reading
            logger.error(f"Price watch ETL: the alerts were not synced ({type(exc).__name__}: {exc})")
    return result


def main() -> int:
    """Run the cycle against the project root; 0 when it ran or skipped, 1 when the list or a platform failed."""
    path = common.products_path()
    if not path.exists():
        logger.info(f"Price watch ETL skipped: no products list at {PRODUCTS_FILE}")
        return 0
    try:
        products = load_products(path)
    except ProductsError as exc:
        logger.error(f"Price watch ETL failed: the products list cannot be read: {exc}")
        return 1
    platforms = sum(len(product.platforms) for product in products)
    logger.info(f"Price watch ETL: {len(products)} products on {platforms} platforms")
    result = run_cycle(products, now=datetime.now(UTC), fetcher=fetch, data_dir=common.data_dir(), rules_file=common.rules_path())
    if result.failed:
        parts = [f"Price watch ETL: {len(result.refused)} of {result.asked} readings refused ({', '.join(result.refused)})"]
        if result.skipped:
            parts.append(f"{len(result.skipped)} more not asked, their platform having refused earlier in the run ({', '.join(result.skipped)})")
        parts.append("the snapshot keeps the rows of the others" if result.written else "nothing was written")
        logger.error("; ".join(parts))
        return 1
    logger.info(f"Price watch ETL: asked {result.asked}, answered {result.answered}, {len(result.rows)} rows written" if result.written else "Price watch ETL: nothing was due")
    if result.alert_counts:
        logger.info(f"Price watch ETL: alerts {result.alert_counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
