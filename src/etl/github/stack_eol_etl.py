"""Mi stack EOL radar ETL — support-cycle awareness via endoflife.date.

Third pillar of stack health on the Tech Radar's "🧮 Mi stack" subtab:
releases (``stack_releases_etl``) + CVEs (``src/etl/security/stack_cves.py``)
+ EOL (this ETL). It asks the keyless, free endoflife.date API which cycles
of the products around the self-hosted stack are still supported, so the
dashboard can badge "plan the upgrade" before a runtime quietly goes EOL.

A product that cannot be read, or whose answer holds no cycle, degrades that
product to a no-cycles record and the run goes on. With fewer than half of
the tracked products answering, the previous files stay and the run ends as
a partial one; when not one of them answers with a cycle, the run fails
instead of exiting 0: a dead source is not a quiet day, and the alert rules
are left alone. In a partial run a product that could not be read keeps its
alert rule until a run reads it again (its record carries ``error``): not
read is not "back in the clear".

The alert rules are half of what the run owes (T-386): they are synced before
the snapshot is saved, and a store that cannot be read or written fails the
run as a dead source does, with nothing saved and the previous files kept.

API note (probed live 2026-09-10): the canonical v1 endpoint is
``GET https://endoflife.date/api/v1/products/{slug}`` (plural, no extension).
The ``api/v1/product/{slug}.json`` shape 404s for every slug; the legacy
``api/{slug}.json`` also works but is superseded. One request per product per
run, paced, keyless.

Slug probe results (2026-09-10, one request each):
- 404 (not tracked — kept in the registry as untracked so the dashboard shows
  an honest "not tracked" badge instead of silence): ``unraid``, ``unraid-os``,
  ``n8n``, ``home-assistant``, ``homeassistant``, ``jellyfin``, ``immich``,
  ``archisteamfarm``, ``tdarr``.
- 200 with real cycle data (wired): ``debian``, ``ubuntu``, ``python`` — the
  runtimes/OSes the homelab actually sits on (containers are Debian/Ubuntu
  based; the dashboard itself is Python 3.10+).

Usage:
    uv run python -m src.etl.github.stack_eol_etl

Output:
    data/stack/eol_{timestamp}.json + eol_latest.json + run_summary_latest.json
    (the last one beside the data files, as it always was)
    data/stack/output/run_summary_{timestamp}.json + run_summary_latest.json

The run summary the Metrics tab reads is the one under ``output/``: the fields
``BaseETL`` writes, with the naive UTC times every summary there carries. A run
that fails leaves only that one, saying that it failed; a partial run writes
nothing, as before.
"""

import json
import os
import shutil
import time
from datetime import UTC, date, datetime
from typing import Any

import requests

from src.alerts import rules_store
from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.utils.datetime_utils import utc_now
from src.utils.file_system import ensure_directories, get_project_root
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("StackEolETL")

OUTPUT_SUBDIR = "data/stack"
ETL_NAME = "stack_eol"
SUMMARY_SUBDIR = "output"  # under OUTPUT_SUBDIR: where the Metrics tab reads the run summaries of every ETL
API_BASE = "https://endoflife.date/api/v1/products"
MAX_CYCLES_PER_PRODUCT = 2  # the 2 newest cycles carry the support story
REQUEST_TIMEOUT = 30
REQUEST_DELAY_SECONDS = 1.0  # courteous pacing between product fetches

# Badge tiers for the dashboard (and anyone else) — thresholds in days.
EOL_CRITICAL_DAYS = 90  # 🔴 EOL within 90 days (or already past)
EOL_WARN_DAYS = 180  # 🟠 EOL within 180 days

# Products whose lifecycle the "🧮 Mi stack" story cares about. ``fetch``
# mirrors the live probe above: the six stack services are NOT covered by
# endoflife.date (404), so they never hit the API — they are still emitted
# with ``tracked: false`` so the tab can render an explicit "not tracked"
# badge. Flip ``fetch`` to True if/when endoflife.date adds coverage.
STACK_EOL_PRODUCTS: list[dict[str, Any]] = [
    # The self-hosted stack itself (labels mirror STACK_REPOS in stack_releases_etl).
    {"product": "n8n", "label": "n8n", "role": "mi_stack", "fetch": False},
    {"product": "home-assistant", "label": "home-assistant", "role": "mi_stack", "fetch": False},
    {"product": "immich", "label": "immich", "role": "mi_stack", "fetch": False},
    {"product": "jellyfin", "label": "jellyfin", "role": "mi_stack", "fetch": False},
    {"product": "archisteamfarm", "label": "ArchiSteamFarm", "role": "mi_stack", "fetch": False},
    {"product": "tdarr", "label": "Tdarr", "role": "mi_stack", "fetch": False},
    # Tracked adjacents: the OS/runtime layer the box depends on.
    {"product": "debian", "label": "Debian", "role": "adjacent", "fetch": True},
    {"product": "ubuntu", "label": "Ubuntu", "role": "adjacent", "fetch": True},
    {"product": "python", "label": "Python", "role": "adjacent", "fetch": True},
]


def product_url(product: str) -> str:
    """Return the endoflife.date v1 URL for one product slug."""
    return f"{API_BASE}/{product}"


@with_retry
def _fetch_product(product: str) -> dict[str, Any]:
    """Fetch one product's v1 payload, retrying transient network/HTTP errors.

    Raises ``requests.HTTPError`` for non-2xx (including 404 — handled by the
    caller) and ``ValueError`` for malformed JSON.
    """
    response = requests.get(product_url(product), headers={"User-Agent": SCRAPER_DEFAULT_USER_AGENT}, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.json()


def _today() -> date:
    """Return today's UTC date (EOL dates are dates, not datetimes)."""
    return datetime.now(UTC).date()


def _parse_date(value: Any) -> date | None:
    """Coerce an API date field into a ``date``; None/booleans/garbage → None.

    endoflife.date v1 uses ``YYYY-MM-DD`` strings (the legacy API sometimes
    used ``false`` for "no date"), so anything that is not a parseable string
    is treated as unknown rather than an error.
    """
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def parse_iso_date(value: Any) -> str | None:
    """Normalize an API date field into ``YYYY-MM-DD``; anything not parseable → None."""
    parsed = _parse_date(value)
    return parsed.isoformat() if parsed else None


def days_until(value: Any, now: date) -> int | None:
    """Whole days from ``now`` to a date field; negative = already past."""
    parsed = _parse_date(value)
    return (parsed - now).days if parsed else None


def _normalize_cycle(raw: dict[str, Any], now: date) -> dict[str, Any]:
    """Map one v1 release cycle onto the persisted cycle shape."""
    latest = raw.get("latest") or {}
    eol = parse_iso_date(raw.get("eolFrom"))
    return {
        "cycle": str(raw.get("name") or ""),
        "release_name": str(raw.get("label") or raw.get("name") or ""),
        "release_date": parse_iso_date(raw.get("releaseDate")),
        "latest_release": str(latest.get("name") or ""),
        "latest_release_date": parse_iso_date(latest.get("date")),
        "eol": eol,
        "support": parse_iso_date(raw.get("eoasFrom")),
        "lts_from": parse_iso_date(raw.get("ltsFrom")),
        "is_lts": bool(raw.get("isLts")),
        "is_maintained": bool(raw.get("isMaintained")),
        "days_to_eol": days_until(eol, now) if eol else None,
    }


def _release_sort_key(raw: dict[str, Any]) -> str:
    """Sort key for "newest cycle first"; unknown release dates sort last."""
    parsed = _parse_date(raw.get("releaseDate"))
    return parsed.isoformat() if parsed else ""


def normalize_cycles(releases: list[dict[str, Any]], now: date) -> list[dict[str, Any]]:
    """Keep the MAX_CYCLES_PER_PRODUCT newest cycles, newest first.

    The v1 API already returns releases newest-first; sorting defensively by
    ``releaseDate`` (unknown dates last) keeps the contract true even if the
    ordering ever changes.
    """
    ordered = sorted(releases, key=_release_sort_key, reverse=True)
    return [_normalize_cycle(raw, now) for raw in ordered[:MAX_CYCLES_PER_PRODUCT]]


def nearest_eol(cycles: list[dict[str, Any]], now: date) -> tuple[str | None, int | None]:
    """Pick the most actionable EOL date across a product's kept cycles.

    Preference order: the soonest still-future EOL (upgrade deadline); if
    every kept cycle is already EOL, the most recently passed one (still a
    live "you are past EOL" signal, unlike an ancient date); None when no
    cycle carries a date. Returns ``(iso_date, days_from_now)``.
    """
    dates = [date.fromisoformat(c["eol"]) for c in cycles if c.get("eol")]
    future = [d for d in dates if d >= now]
    target = min(future) if future else (max(dates) if dates else None)
    if target is None:
        return None, None
    return target.isoformat(), (target - now).days


def normalize_product(payload: dict[str, Any], cfg: dict[str, Any], now: date) -> dict[str, Any]:
    """Normalize one product's v1 envelope (``{"result": …}``) to the output shape."""
    result = payload.get("result") or {}
    cycles = normalize_cycles(result.get("releases") or [], now)
    nearest_iso, days = nearest_eol(cycles, now)
    return {
        "product": cfg["product"],
        "label": str(result.get("label") or cfg["label"]),
        "role": cfg.get("role", ""),
        "tracked": True,
        "cycles": cycles,
        "nearest_eol": nearest_iso,
        "days_to_eol": days,
    }


def _untracked_product(cfg: dict[str, Any], error: str | None = None) -> dict[str, Any]:
    """Build the not-tracked record for a registry entry (zero network)."""
    record: dict[str, Any] = {
        "product": cfg["product"],
        "label": cfg["label"],
        "role": cfg.get("role", ""),
        "tracked": False,
        "cycles": [],
        "nearest_eol": None,
        "days_to_eol": None,
    }
    if error:
        record["error"] = error
    return record


def eol_badge(product: dict[str, Any]) -> tuple[str, str]:
    """Map a persisted product record onto its badge tier.

    Returns ``(symbol, tier)`` with tier one of ``critical`` (red, EOL within
    90 days or past), ``expiring`` (orange, within 180 days), ``ok`` (white,
    fine or no date) and ``untracked`` (dash, endoflife.date does not cover
    the product).
    """
    if not product.get("tracked"):
        return "➖", "untracked"
    days = product.get("days_to_eol")
    if days is None:
        return "⚪", "ok"
    if days < EOL_CRITICAL_DAYS:
        return "🔴", "critical"
    if days < EOL_WARN_DAYS:
        return "🟠", "expiring"
    return "⚪", "ok"


def _note_error(stats: dict[str, Any], product: str, exc: Exception, message: str) -> None:
    """Count one failed reading: ``errors`` (product -> the error, as the summary beside the data files has always carried it) and ``errors_detail`` (one entry per reading, as ``BaseETL`` keeps them, for the summary under ``output/``)."""
    stats["errors"][product] = str(exc)
    stats["errors_detail"].append({"timestamp": utc_now().isoformat(), "message": message, "type": type(exc).__name__, "context": {"product": product}})


def fetch_stack_eol(now: date | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch every fetchable registry product; return records plus run stats.

    Resilient per product: a network failure, a 404 (product dropped by
    endoflife.date) or malformed JSON degrades that one product to a
    no-cycles record and never aborts the run. Registry entries marked
    ``fetch: False`` are emitted as untracked without touching the network.
    ``stats["errors_detail"]`` holds one entry per product that could not be
    read, a 404 included; a product that answers without a cycle is not an
    error, only not read.
    """
    today = now or _today()
    products: list[dict[str, Any]] = []
    fetchable = [cfg for cfg in STACK_EOL_PRODUCTS if cfg.get("fetch")]
    stats: dict[str, Any] = {
        "products_total": len(STACK_EOL_PRODUCTS),
        "products_tracked_expected": len(fetchable),
        "products_ok": 0,
        "errors": {},
        "errors_detail": [],
    }
    for index, cfg in enumerate(STACK_EOL_PRODUCTS):
        if not cfg.get("fetch"):
            products.append(_untracked_product(cfg))
            continue
        logger.info(f"Fetching EOL cycles for {cfg['product']}")
        try:
            payload = _fetch_product(cfg["product"])
            record = normalize_product(payload, cfg, today)
            products.append(record)
            if record["cycles"]:
                stats["products_ok"] += 1
        except requests.HTTPError as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status == 404:
                logger.warning(f"{cfg['product']} is no longer tracked by endoflife.date")
                products.append(_untracked_product(cfg, error="not tracked by endoflife.date"))
                _note_error(stats, cfg["product"], exc, f"{cfg['product']} is no longer tracked by endoflife.date")
            else:
                logger.error(f"HTTP {status} fetching {cfg['product']}: {exc}")
                products.append({**_untracked_product(cfg), "tracked": True, "error": f"HTTP {status}"})
                _note_error(stats, cfg["product"], exc, f"HTTP {status} fetching {cfg['product']}: {exc}")
        except (requests.RequestException, ValueError) as exc:
            logger.error(f"Could not fetch {cfg['product']}: {exc}")
            products.append({**_untracked_product(cfg), "tracked": True, "error": str(exc)})
            _note_error(stats, cfg["product"], exc, f"Could not fetch {cfg['product']}: {exc}")
        if index < len(STACK_EOL_PRODUCTS) - 1:
            time.sleep(REQUEST_DELAY_SECONDS)
    logger.info(f"EOL radar: {stats['products_ok']}/{stats['products_tracked_expected']} tracked products answered")
    return products, stats


def _counts(stats: dict[str, Any]) -> dict[str, Any]:
    """This ETL's own figures for a run summary: the products, how many answered with a cycle, and the errors."""
    return {
        "products_total": stats.get("products_total", 0),
        "products_tracked_expected": stats.get("products_tracked_expected", 0),
        "products_ok": stats.get("products_ok", 0),
        "errors": stats.get("errors", {}),
    }


def _run_summary(status: str, started: datetime, records: int, errors: list[dict[str, Any]], counts: dict[str, Any], output_dir: str) -> dict[str, Any]:
    """The run summary in the shape ``BaseETL.run()`` writes, plus the figures of this ETL (``counts``).

    ``status`` is ``ok`` (the records were saved) or ``failed``: this ETL never ends a saved run empty, it fails
    instead. The times are naive UTC, as in every summary under ``output/``: the orchestrator compares them with
    its own clock. A saved run is a success even with errors in it, as the summary beside the data files says;
    only a run that read nothing fails.
    """
    ended = utc_now()
    begin = started.replace(tzinfo=None) if started.tzinfo else started
    return {
        "etl_name": ETL_NAME,
        "start_time": begin.isoformat(),
        "end_time": ended.isoformat(),
        "duration_seconds": (ended - begin).total_seconds(),
        "records_extracted": records,
        "records_transformed": records,
        "records_loaded": records,
        "records_failed": len(errors),
        "error_count": len(errors),
        "errors_detail": errors,
        "checkpoint_status": None,
        "success": status == "ok",
        "status": status,
        "empty_streak": 0,
        "last_records_at": ended.isoformat() if records else None,
        **counts,
        "output_dir": output_dir,
    }


def _write_run_summaries(output_dir: str, run_summary: dict[str, Any]) -> None:
    """Write the run summary where the Metrics tab reads it: a dated file and its ``run_summary_latest.json`` twin, the same bytes."""
    folder = os.path.join(output_dir, SUMMARY_SUBDIR)
    ensure_directories([folder])
    text = json.dumps(run_summary, indent=2, ensure_ascii=False)
    for name in (f"run_summary_{utc_now().strftime('%Y%m%d_%H%M%S')}.json", "run_summary_latest.json"):
        with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
            f.write(text)


def _note_failed_run(start_time: datetime, stats: dict[str, Any], errors: list[dict[str, Any]], exc: Exception) -> None:
    """Leave the summary of a run that raised under ``output/``: what was read until then, and the error itself.

    Best-effort: a summary that cannot be written is logged, and never replaces the error of the run.
    """
    if not errors:
        errors = [{"timestamp": utc_now().isoformat(), "message": str(exc), "type": type(exc).__name__}]
    output_dir = os.path.join(get_project_root(), OUTPUT_SUBDIR)
    try:
        _write_run_summaries(output_dir, _run_summary("failed", start_time, 0, errors, _counts(stats), output_dir))
    except OSError as failure:
        logger.error(f"Could not write the run summary of the failed run: {failure}")


def save_stack_eol(products: list[dict[str, Any]], stats: dict[str, Any], start_time: datetime | None = None) -> bool:
    """Persist the EOL envelope under ``data/stack/``; return whether files were written.

    Writes a timestamped snapshot, ``eol_latest.json``, a ``run_summary_latest.json``
    beside them with the fields other ETLs expose, and the same run as ``BaseETL``
    writes it under ``output/``. Graceful failure: when less than half of the
    fetchable products answered, the previous last-good ``eol_latest.json`` is kept
    untouched (mirrors ``stack_releases_etl``).
    """
    if stats.get("products_ok", 0) < (stats.get("products_tracked_expected", 0) + 1) // 2:
        logger.warning(f"Partial run ({stats.get('products_ok', 0)}/{stats.get('products_tracked_expected', 0)} products) — keeping previous latest file")
        return False

    output_dir = os.path.join(get_project_root(), OUTPUT_SUBDIR)
    ensure_directories([output_dir])
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    envelope = {
        "generated_at": datetime.now(UTC).isoformat(),
        "source": "endoflife.date",
        "products": products,
    }

    snapshot_file = os.path.join(output_dir, f"eol_{timestamp}.json")
    with open(snapshot_file, "w", encoding="utf-8") as f:
        json.dump(envelope, f, indent=2, ensure_ascii=False)

    latest_file = os.path.join(output_dir, "eol_latest.json")
    shutil.copy2(snapshot_file, latest_file)

    end_time = datetime.now(UTC)
    started = start_time or end_time
    errors = stats.get("errors_detail", [])
    run_summary = {
        "etl_name": ETL_NAME,
        "start_time": started.isoformat(),
        "end_time": end_time.isoformat(),
        "duration_seconds": (end_time - started).total_seconds(),
        "records_extracted": len(products),
        "records_transformed": len(products),
        "records_loaded": len(products),
        "records_failed": len(stats.get("errors", {})),
        "error_count": len(stats.get("errors", {})),
        "success": True,
        **_counts(stats),
        "output_dir": output_dir,
    }
    with open(os.path.join(output_dir, "run_summary_latest.json"), "w", encoding="utf-8") as f:
        json.dump(run_summary, f, indent=2, ensure_ascii=False)
    _write_run_summaries(output_dir, _run_summary("ok", started, len(products), errors, _counts(stats), output_dir))

    logger.info(f"Saved {len(products)} product EOL records to {latest_file}")
    return True


def _sync_alert_rules(products: list[dict[str, Any]]) -> None:
    """Mirror the products EOL-ing within the alert horizon into the shared alert store (T-092), before the snapshot is saved.

    The rules are half of what the run owes (T-386): a store that cannot be read or written raises here and the run
    fails as any other does, with nothing saved. Only the store's own error is caught, to log its type; nothing else
    is taken from the caller.
    """
    try:
        counts = rules_store.sync_stack_eol_rules(products)
    except rules_store.RulesStoreError as exc:  # the type alone: it is what the common log keeps of the failure
        logger.error(f"Mi-stack EOL ETL: the alert rules were not synced ({type(exc).__name__}); the store stays as it was")
        raise
    if counts["created"] or counts["updated"] or counts["resolved"]:
        logger.info(f"Stack EOL alert rules synced: {counts}")


def main() -> None:
    """Run the mi-stack EOL cycles ETL.

    Raises:
        RuntimeError: When not one tracked product answers with a cycle. Nothing was saved, the previous files
            are left in place and the alert rules are not synced. A partial run (fewer than half of them) ends
            as it always did.
        rules_store.RulesStoreError: When the alert-rule store cannot be read or written. Nothing was saved
            either: the rules are synced before the snapshot.
    """
    logger.info("Starting mi-stack EOL cycles ETL")
    start_time = datetime.now(UTC)
    stats: dict[str, Any] = {}
    errors: list[dict[str, Any]] = []
    try:
        products, stats = fetch_stack_eol()
        errors = stats["errors_detail"]
        if not stats["products_ok"]:
            answered = f"{stats['products_ok']}/{stats['products_tracked_expected']}"
            raise RuntimeError(f"Mi-stack EOL ETL read nothing: {answered} tracked products answered with a cycle; nothing was saved and the previous file is kept")
        _sync_alert_rules(products)  # before the save: a store that fails ends the run with the previous files kept
        if save_stack_eol(products, stats, start_time=start_time):
            logger.info(f"Mi-stack EOL ETL complete: {stats['products_ok']}/{stats['products_tracked_expected']} tracked products answered.")
        else:
            logger.warning("Mi-stack EOL ETL produced no usable data; previous outputs kept.")
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + alert sync + save)
        logger.error(f"Mi-stack EOL ETL failed: {exc}")
        _note_failed_run(start_time, stats, errors, exc)
        raise


if __name__ == "__main__":
    main()
