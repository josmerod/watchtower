"""ETL for the OpenRouter model catalog — powers the "New Models" feed.

Fetches the keyless public listing at ``https://openrouter.ai/api/v1/models``
(no API key needed) and turns it into a normalized catalog plus a "new models"
diff against the previous runs:

- Every model record carries id, name, creation date (unix + ISO), context
  length, per-Mtok USD prompt/completion prices (converted from OpenRouter's
  per-token price strings) and provider/modality metadata.
- ``data/benchmarks/openrouter_seen_models.json`` keeps a map of
  ``model id -> first_seen ISO date``. On each run, ids missing from that map
  get ``first_seen = now`` and surface in ``new_models`` (capped at the 30
  newest, newest first); the map is then upserted.
- **Baseline behaviour: the FIRST run ever (empty/absent seen-map) marks the
  whole current catalog as seen and reports an empty ``new_models`` list.**
  New models only start appearing from the second run onwards.

Output (under ``data/benchmarks/``):
- ``openrouter_models_latest.json`` — full snapshot + new-model diff.
- ``openrouter_models_<timestamp>.json`` — timestamped copy.
- ``openrouter_seen_models.json`` — id -> first_seen map (diff state).

Failure policy: when the fetch fails after retries, or answers nothing usable,
the existing files are left untouched (last-good data wins) and the run ends
with ``RuntimeError``; the seen-map is only upserted after the snapshot has
been persisted successfully. A catalog that was read but holds no new model is
not a failure: the snapshot is saved with an empty ``new_models``.

Runnable standalone: ``uv run python -m src.etl.benchmarks.openrouter_models_etl``
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.previous_file import read_previous
from src.exceptions.base import error_text
from src.utils.datetime_utils import read_stamp, utc_stamp
from src.utils.file_system import get_project_root, write_json_whole
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("src.etl.benchmarks.openrouter_models_etl")

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
OUTPUT_LATEST = "openrouter_models_latest.json"
SEEN_MAP_FILE = "openrouter_seen_models.json"
REQUEST_TIMEOUT = 30
NEW_MODELS_CAP = 30


def get_data_dir() -> Path:
    """Return the ``data/benchmarks`` directory, creating it if needed."""
    data_dir = Path(get_project_root()) / "data" / "benchmarks"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


@with_retry
def _fetch_raw() -> dict[str, Any]:
    """Fetch the raw catalog JSON (retried on transient errors by ``with_retry``)."""
    response = requests.get(OPENROUTER_MODELS_URL, headers={"User-Agent": SCRAPER_DEFAULT_USER_AGENT, "Accept": "application/json"}, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.json()


def fetch_models_catalog() -> list[dict[str, Any]] | None:
    """Fetch the OpenRouter model catalog.

    Returns:
        The raw ``data`` list of model records, or ``None`` on any failure
        (logged, never raised).
    """
    try:
        body = _fetch_raw()
    except Exception as e:  # broad by design: fetch seam is patchable; contract is "never raise" (see test_failure_returns_none)
        logger.error(f"OpenRouter catalog fetch failed: {error_text(e)}")
        return None
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list) or not data:
        logger.warning(f"OpenRouter catalog response had no usable data (keys={sorted(body) if isinstance(body, dict) else type(body).__name__}).")
        return None
    logger.info(f"Fetched OpenRouter catalog: {len(data)} models.")
    return data


def parse_price_per_mtok(value: Any) -> float | None:
    """Convert an OpenRouter per-token price string to USD per 1M tokens.

    OpenRouter prices are strings like ``"0.000000834"`` (USD per single
    token). ``"0"`` maps to ``0.0`` (free); missing/invalid/negative values
    map to ``None`` (OpenRouter emits a few negative placeholder prices that
    carry no display meaning).
    """
    if value is None:
        return None
    try:
        per_token = float(str(value).strip())
    except (ValueError, TypeError):
        return None
    if per_token < 0:
        return None
    return round(per_token * 1_000_000, 6)


def _provider_of(model_id: str, name: str) -> str | None:
    """Derive the provider/author slug from the model id or display name."""
    if "/" in model_id:
        return model_id.split("/", 1)[0]
    if ":" in name:
        return name.split(":", 1)[0].strip()
    return None


def parse_model(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize a raw OpenRouter model record into the persisted schema.

    Returns:
        The normalized dict, or ``None`` when the record has no usable id.
    """
    model_id = str(raw.get("id") or "").strip()
    if not model_id:
        return None
    name = str(raw.get("name") or model_id)
    created = raw.get("created")
    try:
        created = int(created) if created is not None else None
    except (ValueError, TypeError):
        created = None
    raw_architecture = raw.get("architecture")
    architecture = raw_architecture if isinstance(raw_architecture, dict) else {}
    raw_pricing = raw.get("pricing")
    pricing = raw_pricing if isinstance(raw_pricing, dict) else {}
    return {
        "id": model_id,
        "name": name,
        "created": created,
        "created_iso": datetime.fromtimestamp(created, tz=UTC).isoformat() if created is not None else None,
        "context_length": raw.get("context_length"),
        "prompt_price_per_mtok": parse_price_per_mtok(pricing.get("prompt")),
        "completion_price_per_mtok": parse_price_per_mtok(pricing.get("completion")),
        "provider": _provider_of(model_id, name),
        "modality": architecture.get("modality"),
        "input_modalities": architecture.get("input_modalities") or [],
        "output_modalities": architecture.get("output_modalities") or [],
        "tokenizer": architecture.get("tokenizer"),
    }


def load_seen_map() -> dict[str, str]:
    """Load the id -> first_seen map; an empty map before the first run.

    A map that is there and cannot be read whole ends the reading with ``ETLError``, before the catalog is asked (T-496):
    the run writes the map again, and one taken as empty would list every model of the catalog as new and date it as seen
    now, for good. One line at ERROR says how it could not be read. Until 2026-12-09 such a map gave an empty one, with
    a warning, as a first run.

    Raises:
        ETLError: The map is there and cannot be read whole.
    """
    seen = read_previous(get_data_dir() / SEEN_MAP_FILE, what="map of models", shape=dict, each=str, logger=logger)
    return {} if seen is None else dict(seen)


def _first_tracked(stamps: Iterable[str]) -> str | None:
    """The oldest of ``stamps`` by the instant each names, written as a stamp with its zone; ``None`` when none names a moment.

    ``min()`` over the texts was wrong on a seen map of both kinds, which a file holds since a stamp names its zone
    (T-409): on the same day a space sorts before ``T`` whatever the hour. Each stamp is read through ``read_stamp()``.
    One that names no moment is left out and said at WARNING: it never failed the run, and it does not now.
    """
    moments: list[datetime] = []
    unreadable = 0
    for stamp in stamps:
        try:
            moments.append(read_stamp(stamp))
        except ValueError:
            unreadable += 1
    if unreadable:
        logger.warning(f"Stamps of the seen-map that name no moment, left out of tracked_since: {unreadable}")
    return utc_stamp(min(moments)) if moments else None


def diff_new_models(models: list[dict[str, Any]], seen: dict[str, str], now_iso: str) -> dict[str, Any]:
    """Diff the catalog against the seen-map and produce the new-models feed.

    Args:
        models: Normalized model records (id field required).
        seen: Current ``id -> first_seen ISO`` map (empty = first run ever).
        now_iso: Timestamp to stamp on newly discovered ids.

    Returns:
        ``{"is_baseline", "new_models", "seen_map", "tracked_since"}`` where
        ``new_models`` is capped at ``NEW_MODELS_CAP`` entries, newest first
        (by model creation date), each carrying a ``first_seen`` field.
    """
    is_baseline = not seen
    unseen = [m for m in models if m["id"] not in seen]
    unseen.sort(key=lambda m: m.get("created") or 0, reverse=True)

    new_models: list[dict[str, Any]] = []
    if not is_baseline:
        new_models = [{**m, "first_seen": now_iso} for m in unseen[:NEW_MODELS_CAP]]
        if len(unseen) > NEW_MODELS_CAP:
            logger.info(f"{len(unseen)} new models discovered; capping feed at {NEW_MODELS_CAP}.")

    updated_seen = dict(seen)
    stamp = now_iso if is_baseline else None
    for m in unseen:
        updated_seen[m["id"]] = stamp or now_iso
    tracked_since = _first_tracked(updated_seen.values()) or now_iso

    return {"is_baseline": is_baseline, "new_models": new_models, "seen_map": updated_seen, "tracked_since": tracked_since}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    """Write ``data`` as pretty JSON to ``path``, whole or not at all."""
    write_json_whole(path, data)


def save_json(data: dict[str, Any], filename: str) -> Path:
    """Write ``data`` to ``data/benchmarks/<filename>`` and return the path."""
    out_path = get_data_dir() / filename
    _write_json(out_path, data)
    logger.info(f"Saved {filename} to {out_path}")
    return out_path


def run() -> None:
    """Fetch the OpenRouter catalog and persist snapshot + new-model diff.

    On failure the previous outputs are kept untouched (last-good wins), the
    seen-map is not modified and the run raises ``RuntimeError``: when the
    catalog could not be fetched, or when it parsed to zero models. A catalog
    with no new model is saved as usual.

    Raises:
        RuntimeError: When the catalog could not be fetched or parsed to zero models.
        ETLError: When the seen-map is there and cannot be read whole (``load_seen_map``).
            Nothing was asked and nothing was saved.
    """
    logger.info("Starting OpenRouter models catalog fetch...")
    # The map is read before the catalog is asked: one that cannot be read whole ends the run here, with nothing asked and nothing written.
    seen = load_seen_map()
    raw = fetch_models_catalog()
    if not raw:
        raise RuntimeError("OpenRouter models ETL read nothing: the catalog could not be fetched (reason logged above); nothing was saved and the previous files are kept")

    now_iso = datetime.now(UTC).isoformat()
    models = sorted((parsed for parsed in (parse_model(r) for r in raw) if parsed), key=lambda m: m.get("created") or 0, reverse=True)
    if not models:
        raise RuntimeError("OpenRouter models ETL read nothing: the catalog parsed to zero models; nothing was saved and the previous files are kept")

    diff = diff_new_models(models, seen, now_iso)

    output = {
        "source": "openrouter.ai",
        "source_url": OPENROUTER_MODELS_URL,
        "generated_at": now_iso,
        "total_models": len(models),
        "tracked_since": diff["tracked_since"],
        "new_models_count": len(diff["new_models"]),
        "is_baseline_run": diff["is_baseline"],
        "new_models": diff["new_models"],
        "models": models,
    }
    save_json(output, OUTPUT_LATEST)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    save_json(output, f"openrouter_models_{timestamp}.json")

    # Upsert the seen-map only after the snapshot has been persisted.
    save_json(diff["seen_map"], SEEN_MAP_FILE)
    logger.info(f"Done: {len(models)} models, {len(diff['new_models'])} new (baseline={diff['is_baseline']}).")


if __name__ == "__main__":
    run()
