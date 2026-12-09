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
which the Notifications tab shows; the rule is resolved when the price goes back above or the product leaves the list.
A rule is the user's alert, and resolving one by accident is worse than keeping it a day longer, so:
* a platform of the list no adapter reads (a typo) is an error: its reading is not made, the other platforms of the
  product are read as usual, and the run exits 1;
* a product the run could not judge on every platform — an unknown one, a reading refused with no previous row,
  nothing due and no previous row — keeps its alert when it has one and no row under the target: its rule is left as it is
  for the run, neither written over nor resolved (``sync_price_rules(retain=...)``), while the alerts of the other
  products are synced (T-386 (5)); the line says so and the run exits 1. The next run that reads every platform of
  the product syncs it again.

A sync of the alerts that raises fails the run too, and so does a store that cannot be read or written (T-386): ``rules_store`` raises
for it, nothing is written over it, and nothing counts as created before it is on the disk. What was read stays written, and the
alerts are tried again on the next run: they are synced on every run, from the rows the snapshot carries, whether or not something
was due.

A previous snapshot that cannot be read — not JSON, or unreadable — does not stop the run (T-386 (5)): it is a file the run writes
again. The run goes on without the rows it held, so the platforms not read this run have no row until their next reading, and a
product under its target on a platform read this run gets its alert from that platform alone meanwhile. The alerts that could be
resolved by accident are kept, as above. The log keeps the type of the error, the summary says it, and the run exits 1.

Run it through ``.agents/skills/etl-pipeline/scripts/run_etl_temp_root.py``; it never writes the list.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from src.alerts import rules_store
from src.etl.price_watch import common, history, state
from src.etl.price_watch.adapters import ADAPTERS
from src.etl.price_watch.adapters.base import Adapter, Offer
from src.etl.price_watch.common import SourceError, logger
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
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
    unknown: list[str] = field(default_factory=list)  # "<product id>/<platform>" of every platform of the list no adapter reads
    held: list[str] = field(default_factory=list)  # the products whose rule this run left as it was (``retain``), so that the alert is kept
    alerts_failed: bool = False  # whether the alert sync raised: what was read stays written, and the sync is tried again on the next run
    previous_unreadable: bool = False  # whether the previous snapshot could not be read: the run went on without the rows it held
    written: bool = False  # whether the snapshot was written
    failed: bool = False  # whether a reading was refused or not asked, a platform is unknown, an alert was kept, the previous snapshot could not be read, or the alerts were not synced
    alert_counts: dict[str, int] = field(default_factory=dict)


def history_file(data_dir: Path, product_id: str) -> Path:
    """``history/<product id>.json`` under ``data_dir``."""
    return data_dir / common.HISTORY_DIR_NAME / f"{product_id}.json"


def previous_rows(data_dir: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """The rows of the last snapshot, by product and platform; none when there is no snapshot yet.

    Raises:
        ValueError: The snapshot exists and is not JSON or cannot be read. The caller goes on without it and says so.
    """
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


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def alerts_at_risk(not_judged: dict[str, list[str]], rows: list[dict[str, Any]], rules_file: Path) -> list[tuple[str, list[str]]]:
    """The products whose alert the sync would resolve while a platform of theirs has no row this run: they have a rule, and no row
    under the target. Resolving one by accident is worse than keeping it a day longer, so the caller leaves the rule alone and says so.

    Raises:
        rules_store.RulesStoreError: The store cannot be read.

    Args:
        not_judged: Per product of the list, its platforms without a row this run: an unknown one, a reading refused or not asked with
            no previous row, nothing due and no previous row.
        rows: The rows of this run.
        rules_file: The shared alert store.

    Returns:
        ``(product id, its platforms without a row)`` of every product at risk.
    """
    if not not_judged:
        return []
    stored = {str(rule.get("id")) for rule in rules_store.load_rules(rules_file) if isinstance(rule, dict)}
    at_risk = []
    for product_id, platforms in not_judged.items():
        if rules_store.price_rule_id(product_id) not in stored:
            continue  # no alert, nothing that could resolve by accident
        product_rows = [row for row in rows if str(row.get("product_id")) == product_id]
        if rules_store.build_price_rule(product_rows) is None:
            at_risk.append((product_id, platforms))
    return at_risk


def _unreads(at_risk: list[tuple[str, list[str]]], unknown: list[str]) -> str:
    """``mx-keys-s: amzon is unknown; m705: shopmania without a reading this run``."""
    parts = []
    for product_id, platforms in at_risk:
        reasons = [f"{platform} is unknown" if f"{product_id}/{platform}" in unknown else f"{platform} without a reading this run" for platform in platforms]
        parts.append(f"{product_id}: {', '.join(reasons)}")
    return "; ".join(parts)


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
    try:
        carried = previous_rows(data_dir)
    except ValueError as exc:  # not JSON, or cannot be read
        # A file this run writes again when it reads something: the run goes on without the rows it held, and says so. The alerts are
        # safe: a product with an alert and no row under the target this run is kept, not resolved (alerts_at_risk).
        logger.error(f"Price watch ETL: the previous snapshot cannot be read ({type(exc.__cause__ or exc).__name__}); the run goes on without the rows it held")  # the type alone: no message, no path
        carried = {}
        result.previous_unreadable = result.failed = True
    refusing: set[str] = set()  # the platforms that answered 403 or 429 in this run
    rowed: set[tuple[str, str]] = set()  # the product and platform pairs with a row this run
    not_judged: dict[str, list[str]] = {}  # per product of the list, its platforms without a row this run

    for product in products:
        readings_file = history_file(data_dir, product.id)
        readings = history.read_history(readings_file)
        for platform, lookup in product.platforms.items():
            adapter = adapters.get(platform)
            if adapter is None:  # a typo in the list: nothing is read on a platform the ETL does not know, and the run says so
                result.unknown.append(f"{product.id}/{platform}")
                logger.error(f"{product.name}: the platform {platform!r} is unknown (known: {', '.join(adapters)}); its reading is not made and the run fails")
                continue
            key = state.check_key(product.id, platform)
            last = carried.get((product.id, platform))
            if not state.is_due(platform, checks.get(key), now):
                if last:
                    result.rows.append(last)
                    rowed.add((product.id, platform))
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
                    # What happened, by its class and its status: the errors of fetch are built with the address, which can carry a key (T-410)
                    logger.warning(f"{product.name} on {adapter.label} ({key}) was not read: {error_text(exc)}; the previous data stays")
                    if exc.status in REFUSAL_STATUSES:
                        refusing.add(platform)
            if page is None:  # a reading not made: the previous row stays and the platform is asked again tomorrow, not next cycle
                if last:
                    result.rows.append(last)
                    rowed.add((product.id, platform))
                if platform not in state.EVERY_CYCLE:
                    checks = state.record(checks, product.id, platform, now)
                continue
            result.answered += 1
            result.rows.append(read_product(product, platform, adapter, page, lookup, readings_file, readings, now))
            rowed.add((product.id, platform))
            readings = history.read_history(readings_file)
            checks = state.record(checks, product.id, platform, now)
        unread = [platform for platform in product.platforms if (product.id, platform) not in rowed]
        if unread:
            not_judged[product.id] = unread

    result.failed = result.previous_unreadable or bool(result.refused or result.skipped or result.unknown)
    if result.answered:
        common.write_json(data_dir / common.SNAPSHOT_FILE_NAME, {"generated_at": common.utc_now_iso(now), "products": len(products), "rows": result.rows})
        result.written = True
    if result.asked:
        state.write_state(data_dir / common.STATE_FILE_NAME, checks)
    if rules_file is not None:  # on every run, from the rows the snapshot carries: one with nothing due retries a sync that failed (T-386 (5))
        try:
            _sync_alerts(result, not_judged, rules_file)
        except rules_store.RulesStoreError as exc:  # the store cannot be read or written: nothing is written over it, and the alerts wait for the next run
            logger.error(f"Price watch ETL: the alerts were not synced ({type(exc).__name__})")
            result.alerts_failed = result.failed = True
    return result


def _sync_alerts(result: CycleResult, not_judged: dict[str, list[str]], rules_file: Path) -> None:
    """Sync the alerts of ``result.rows``, leaving alone the rule of a product the run could not judge on every platform.

    Raises:
        rules_store.RulesStoreError: The store cannot be read, or the write did not reach the disk. The store keeps what it had.
    """
    at_risk = alerts_at_risk(not_judged, result.rows, rules_file)
    result.held = [product_id for product_id, _ in at_risk]
    # The sync resolves the rule of a product with no row under the target, and a platform without a row says nothing about the
    # price: that rule is left as it is, neither written over nor resolved, and the alerts of the other products are synced.
    result.alert_counts = rules_store.sync_price_rules(result.rows, rules_file=rules_file, retain=result.held)
    if result.held:
        result.failed = True
        _say_kept(at_risk, result.unknown)


def _say_kept(at_risk: list[tuple[str, list[str]]], unknown: list[str]) -> None:
    """Say which alerts were kept for the run and why: each product, and its platform without a reading this run."""
    one = len(at_risk) == 1
    alert = f"the {'alert' if one else 'alerts'} of {_count(len(at_risk), 'product')} of the list {'was' if one else 'were'} not synced"
    kept = "it is kept as it was until a run reads every platform of the product" if one else "they are kept as they were until a run reads every platform of each"
    logger.error(f"Price watch ETL: {alert}: {'it has' if one else 'they have'} a platform without a reading this run ({_unreads(at_risk, unknown)}); {kept}")


def _failure_parts(result: CycleResult) -> list[str]:
    """The summary of a failed run, without its prefix: what happened, each part only when it happened, then what was kept."""
    parts = []
    if result.previous_unreadable:
        parts.append("the previous snapshot could not be read")
    if result.refused:
        parts.append(f"{len(result.refused)} of {result.asked} readings refused ({', '.join(result.refused)})")
    if result.skipped:
        parts.append(f"{len(result.skipped)} more not asked, their platform having refused earlier in the run ({', '.join(result.skipped)})")
    if result.unknown:
        parts.append(f"{_count(len(result.unknown), 'platform')} of the list {'is' if len(result.unknown) == 1 else 'are'} unknown ({', '.join(result.unknown)})")
    if result.held:
        one = len(result.held) == 1
        parts.append(f"the {'alert' if one else 'alerts'} of {_count(len(result.held), 'product')} {'was' if one else 'were'} kept, not synced ({', '.join(result.held)})")
    if result.alerts_failed:
        parts.append("the other alerts were not synced either; they are all tried again on the next run" if result.held else "the alerts were not synced; they are tried again on the next run")
    if result.written:
        if result.previous_unreadable:
            parts.append("the new snapshot holds only the rows read this run")
        elif result.refused or result.skipped or result.unknown or result.held:
            parts.append("the snapshot keeps the rows of the others")
        else:
            parts.append("the prices were read and written")
    else:
        parts.append("nothing was written, and the snapshot stays as it is" if result.previous_unreadable else "nothing was written")
    return parts


def main() -> int:
    """Run the cycle against the project root.

    Returns:
        0 when it ran or skipped; 1 when the list cannot be read, a platform refused or is unknown, an alert was kept, the previous
        snapshot could not be read, the history of a product could not be read whole, or the alerts were not synced.
    """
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
    try:
        result = run_cycle(products, now=datetime.now(UTC), fetcher=fetch, data_dir=common.data_dir(), rules_file=common.rules_path())
    except ETLError as exc:  # the history of a product is there and cannot be read whole: the cycle ended before it wrote anything
        logger.error(f"Price watch ETL failed: {error_text(exc)}")
        return 1
    if result.failed:
        logger.error(f"Price watch ETL: {'; '.join(_failure_parts(result))}")
        return 1
    logger.info(f"Price watch ETL: asked {result.asked}, answered {result.answered}, {len(result.rows)} rows written" if result.written else "Price watch ETL: nothing was due")
    if result.alert_counts:
        logger.info(f"Price watch ETL: alerts {result.alert_counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
