"""Keyless model leaderboard: one ETL for the Benchmarks tab (T-038).

Reads, without any API key:

- OpenRouter, ``GET https://openrouter.ai/api/v1/models?output_modalities=text,image``: one request for every model
  OpenRouter routes, with its prices, its limits, its knowledge cutoff and the Intelligence Index OpenRouter republishes
  (Artificial Analysis).
- models.dev, ``GET https://models.dev/api.json``: the release date and the open-weights flag of each model, asked for
  with ``If-None-Match``: a 304 keeps the catalog the previous run cached.
- LMArena, through the Hugging Face datasets server (``lmarena-ai/leaderboard-dataset``): the first page of the text
  board in its three categories (overall, coding, math) and of the ``text_to_image`` board.

Writes three files under ``data/benchmarks/``, each as soon as its own sources are in. A source that fails never stops
the others and the file it feeds keeps its previous copy:

- ``model_leaderboard_latest.json``: one row per text-to-text model OpenRouter routes.
- ``llm_leaderboard.json``: the text board of LMArena, one entry per model.
- ``arena_image_latest.json``: the ``text_to_image`` board of LMArena, with the price per image OpenRouter charges.

The three files are validated against ``src.models.benchmarks`` before they are written.

Failure policy: one WARNING per source or page that fails, never an ERROR for a source that merely has no records; the
run exits non-zero only when nothing could be written. A 4xx is final; a timeout, a connection error, a 5xx or a body
that is not JSON gets one more attempt. About a second passes between two requests, and a table of the Arena costs at
most ``ARENA_TABLE_BUDGET`` seconds, its attempts and pauses included (T-328).

The Arena names its models otherwise than OpenRouter, and the rules that join the two are kept by hand
(``normalize_name``, ``loose_name``). A board where fewer entries than ``ARENA_MATCH_FLOOR`` join a model of
OpenRouter gets one WARNING with the names that join nothing: the sources write their names otherwise now.
``Tests/etl/test_model_leaderboard_etl.py`` keeps the pairs of 2026-12-02 and fails when the rules stop joining them.

Runnable standalone: ``uv run python -m src.etl.benchmarks.model_leaderboard_etl``
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

import requests

from src.models.benchmarks import (
    ArenaImageEntryModel,
    ArenaImageEnvelopeModel,
    ArenaTextEntryModel,
    LlmLeaderboardEnvelopeModel,
    ModelLeaderboardEnvelopeModel,
    ModelLeaderboardRowModel,
)
from src.utils.file_system import get_project_root, write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.benchmarks.model_leaderboard_etl")

USER_AGENT = "watchtower-etl/1.0"
OPENROUTER_URL = "https://openrouter.ai/api/v1/models"
MODELSDEV_URL = "https://models.dev/api.json"
LMARENA_URL = "https://datasets-server.huggingface.co/filter"
LMARENA_DATASET = "lmarena-ai/leaderboard-dataset"

# What the credits line under each table says. ``SOURCE_ORDER`` also fixes the order of the sources in a file.
SOURCES: dict[str, dict[str, str]] = {
    "modelsdev": {"name": "models.dev", "url": "https://models.dev", "licence": "MIT"},
    "openrouter": {"name": "OpenRouter", "url": OPENROUTER_URL, "licence": ""},
    "lmarena": {"name": "LMArena", "url": "https://huggingface.co/datasets/lmarena-ai/leaderboard-dataset", "licence": "CC BY 4.0"},
}
SOURCE_ORDER = ("modelsdev", "openrouter", "lmarena")

OUTPUT_LEADERBOARD = "model_leaderboard_latest.json"
OUTPUT_LLM_LEADERBOARD = "llm_leaderboard.json"
OUTPUT_IMAGE = "arena_image_latest.json"
MODELSDEV_CACHE = "model_leaderboard_modelsdev_cache.json"

# OpenRouter answers in under a second and models.dev (6 MB) in about three; a page of the Arena dataset takes from
# half a second to more than a minute.
OPENROUTER_TIMEOUT = 30
MODELSDEV_TIMEOUT = 60
ARENA_TIMEOUT = 90
REQUEST_TIMEOUT = 30
REQUEST_PAUSE = 1.0
RETRY_PAUSE = 2.0
# Everything a table of the Arena may cost, its second attempt and the pause before it included (T-328). The datasets
# server hangs or answers a 5xx often: an attempt that hangs spends the budget and gets no second one, so the four
# tables of a run occupy a worker for about six minutes at most, where before each could take 90 + 2 + 90 seconds.
ARENA_TABLE_BUDGET = 90.0

ARENA_TEXT_CONFIG = "text"
ARENA_IMAGE_CONFIG = "text_to_image"
ARENA_TEXT_CATEGORIES = ("overall", "coding", "math")
ARENA_PAGE_SIZE = 100
BLEND_INPUT_PER_OUTPUT = 3
# The least share of a board's entries that must name a model of OpenRouter, per config, under which the run warns
# that the two sources no longer write the names the join rules expect (T-328). On 2026-12-02, 84 to 86 of 100
# entries of each text board joined, and 35 of 88 on the image board, where OpenRouter routes few of the models.
ARENA_MATCH_FLOOR = {ARENA_TEXT_CONFIG: 0.4, ARENA_IMAGE_CONFIG: 0.2}

_GROUP = re.compile(r"\([^)]*\)")  # the mode in parentheses: "(High)", "(Medium)"
_SQUARE = re.compile(r"\[[^\]]*\]")  # a bracket: the same mode on the text board, the variant on the image board ("[max]")
_BRACKETS = re.compile(r"[\[\]]")
_PREFIX = re.compile(r"^[^:()\[]{1,40}:\s*")  # the vendor before the name: "Anthropic: "
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_DATE = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$")
_POINT_ZERO = re.compile(r"(?<=\d)\.0(?!\d)")  # the ".0" of a version says nothing: "3.0" is "3"
_DATE_TOKEN = re.compile(r"\d{4}|\d{8}")  # a date at the end of a name: "2512" (MMYY), "20260910"
_MONTH_DAY = re.compile(r"(?:0[1-9]|1[0-2]) (?:0[1-9]|[12]\d|3[01])")  # the same, written "06-05"
_FLUFF = frozenset({"preview", "beta"})  # words one of the two sources writes and the other leaves out


class _Reply(NamedTuple):
    status: int
    headers: dict[str, str]
    body: bytes
    elapsed: float
    url: str


class _Json(NamedTuple):
    status: int
    headers: dict[str, str]
    body: Any
    url: str


class ArenaPage(NamedTuple):
    rows: list[dict[str, Any]]
    size: int | None


_LAST_REQUEST_AT = 0.0


def get_data_dir() -> Path:
    """Return the ``data/benchmarks`` directory, creating it if needed."""
    data_dir = Path(get_project_root()) / "data" / "benchmarks"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


# --- names and small conversions -------------------------------------------------------------------------------


def _tokens(name: Any, *, keep_square: bool = False) -> list[str]:
    """The words a name is compared by: lower-case ASCII, a vendor prefix out, punctuation as spaces. A group in
    parentheses goes, and so does one in square brackets unless ``keep_square``: on the image board of the Arena the
    brackets name the variant, not a mode."""
    text = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode("ascii").lower()
    text = _POINT_ZERO.sub("", text)
    text = _GROUP.sub(" ", text)
    text = _BRACKETS.sub(" ", text) if keep_square else _SQUARE.sub(" ", text)
    text = _PREFIX.sub("", text, count=1)
    return _NON_ALNUM.sub(" ", text).split()


def normalize_name(name: Any) -> str:
    """A key two names of the same model share: case, punctuation, the mode in brackets and a vendor prefix are out."""
    return " ".join(_tokens(name))


def loose_name(name: Any) -> str:
    """``normalize_name`` one step looser, for a model the Arena names otherwise than OpenRouter: the words
    ``preview`` and ``beta`` are out, and so is a date at the end (``2512``, ``20260910``, ``06-05``)."""
    return " ".join(_loose(_tokens(name)))


def _loose(tokens: list[str]) -> list[str]:
    tokens = [token for token in tokens if token not in _FLUFF]
    if len(tokens) >= 2 and _DATE_TOKEN.fullmatch(tokens[-1]):
        return tokens[:-1]
    if len(tokens) >= 3 and _MONTH_DAY.fullmatch(" ".join(tokens[-2:])):
        return tokens[:-2]
    return tokens


def _canonical_key(value: Any) -> str:
    """A canonical id without the dot-or-dash difference: models.dev writes ``claude-fable-5-2``, OpenRouter ``5.2``."""
    return str(value or "").replace(".", "-").lower()


def parse_price_per_1m(value: Any) -> float | None:
    """Convert an OpenRouter per-token price string to USD per 1M tokens.

    ``"0"`` maps to ``0.0`` (free); missing, invalid and negative values map to ``None`` (OpenRouter writes ``-1`` for
    the models whose price varies with the request).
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


def _usd(value: Any) -> float | None:
    """A price the source gives in USD, as a float; missing, invalid and negative values give ``None``."""
    if value is None:
        return None
    try:
        amount = float(str(value).strip())
    except (ValueError, TypeError):
        return None
    return amount if amount >= 0 else None


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _int(value: Any) -> int | None:
    number = _float(value)
    return int(number) if number is not None else None


def _positive_int(value: Any) -> int | None:
    number = _int(value)
    return number if number is not None and number > 0 else None


def _dict(value: Any) -> dict[str, Any]:
    """The value when it is a dictionary, else an empty one."""
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def clean_release_date(value: Any) -> str | None:
    """A release date of models.dev as ``YYYY-MM-DD``, or ``YYYY-MM`` when it gives no day.

    A date that is not a date, or the placeholder ``1970-01-01`` the catalog uses for unknown dates, gives ``None``.
    """
    text = _text(value)
    if not text:
        return None
    matched = _DATE.match(text)
    if not matched:
        return None
    year = int(matched.group(1))
    try:
        date = datetime(year, int(matched.group(2) or 1), int(matched.group(3) or 1))
    except ValueError:
        return None
    return text if date.year > 1970 else None


def _header(headers: dict[str, str], name: str) -> str | None:
    return next((value for key, value in headers.items() if key.lower() == name), None)


def _shape(body: Any) -> str:
    return f"keys={sorted(body)}" if isinstance(body, dict) else f"{len(body)} items" if isinstance(body, list) else type(body).__name__


# --- OpenRouter ------------------------------------------------------------------------------------------------


def _name_keys(model_id: str, name: str, normalizer: Callable[[Any], str]) -> set[str]:
    """The names an Arena entry may use for the model, through ``normalizer``: its name, its slug, and the vendor in
    front of the slug."""
    slug = model_id.split("/", 1)[1] if "/" in model_id else model_id
    vendor = name.split(":", 1)[0] if ":" in name else ""
    return {key for key in (normalizer(name), normalizer(slug), normalizer(f"{vendor} {slug}")) if key}


def _openrouter_keys(model_id: str, name: str) -> set[str]:
    return _name_keys(model_id, name, normalize_name)


def _openrouter_loose_keys(model_id: str, name: str) -> set[str]:
    return _name_keys(model_id, name, loose_name)


def _openrouter_preference(model_id: str, name: str, is_alias: bool, price: float | None) -> tuple[bool, bool, bool, bool, float, str]:
    """Lower is the record to keep when several share a name: a model over an alias, the base over a ``:batch`` or
    ``:free`` variant, the plain name over one with a mode, with a date or with the word preview or beta, the fuller
    price."""
    has_variant = ":" in (model_id.split("/", 1)[1] if "/" in model_id else model_id)
    tokens = _tokens(name)
    carries_fluff = len(_loose(tokens)) != len(tokens)
    return (is_alias, has_variant, bool(_GROUP.search(name)), carries_fluff, -(price if price is not None else -1.0), model_id)


def parse_openrouter_record(raw: Any) -> dict[str, Any] | None:
    """Normalize a raw OpenRouter record into the row of the leaderboard, with what OpenRouter alone says of it.

    Returns:
        The row, or ``None`` when the record has no usable id. Keys that start with ``_`` serve the joins and are gone
        from the written row (``public_row``).
    """
    if not isinstance(raw, dict):
        return None
    model_id = str(raw.get("id") or "").strip()
    if not model_id:
        return None
    name = str(raw.get("name") or "").strip() or model_id.split("/")[-1]
    creator = model_id.split("/", 1)[0].lstrip("~") if "/" in model_id else ""
    architecture = _dict(raw.get("architecture"))
    pricing = _dict(raw.get("pricing"))
    top_provider = _dict(raw.get("top_provider"))
    intelligence = _dict(_dict(raw.get("benchmarks")).get("artificial_analysis"))

    lookup = [model_id.lstrip("~").split(":", 1)[0]]
    slug = str(raw.get("canonical_slug") or "").strip().lstrip("~")
    if slug and slug not in lookup:
        lookup.append(slug)
    target = _dict(raw.get("alias_target"))
    if target.get("slug") and str(target["slug"]).lstrip("~") not in lookup:
        lookup.append(str(target["slug"]).lstrip("~"))

    price_input = parse_price_per_1m(pricing.get("prompt"))
    price_output = parse_price_per_1m(pricing.get("completion"))
    price_cache = parse_price_per_1m(pricing.get("input_cache_read"))
    context_length = _positive_int(raw.get("context_length"))
    max_output = _positive_int(top_provider.get("max_completion_tokens"))
    knowledge = _text(raw.get("knowledge_cutoff"))
    index = _float(intelligence.get("intelligence_index"))
    has_repository = bool(_text(raw.get("hugging_face_id")))
    # OpenRouter's pricing.image is a price per image only on the models it bills per image: those have no price per
    # prompt token. On a text model the same field is what an image input costs per token.
    image_price = _usd(pricing.get("image"))
    price_per_image = image_price if image_price and parse_price_per_1m(pricing.get("prompt")) in (None, 0.0) else None

    return {
        "id": model_id,
        "name": name,
        "creator": creator,
        "open_weights": has_repository,
        "release_date": None,
        "knowledge_cutoff": knowledge,
        "context_length": context_length,
        "max_output_tokens": max_output,
        "price_input_per_1m": price_input,
        "price_output_per_1m": price_output,
        "price_cache_read_per_1m": price_cache,
        "price_blended_3_to_1": blend_price(price_input, price_output),
        "intelligence_index": index,
        "aa_sub_indexes": {key: value for key, value in ((str(key), _float(number)) for key, number in intelligence.items()) if key != "intelligence_index" and key.endswith("_index") and value is not None},
        "price_per_image": price_per_image,
        "arena": None,
        "provenance": {
            "price": ["openrouter"] if any(price is not None for price in (price_input, price_output, price_cache)) else [],
            "intelligence_index": ["openrouter"] if index is not None else [],
            "arena": [],
            "release_date": [],
            "knowledge_cutoff": ["openrouter"] if knowledge else [],
            "open_weights": ["openrouter"] if has_repository else [],
            "context_length": ["openrouter"] if context_length is not None else [],
            "max_output_tokens": ["openrouter"] if max_output is not None else [],
        },
        "_is_text": is_text_record(raw),
        "_makes_images": "image" in (architecture.get("output_modalities") or []),
        "_keys": _openrouter_keys(model_id, name),
        "_loose_keys": _openrouter_loose_keys(model_id, name),
        "_lookup_ids": lookup,
        "_preference": _openrouter_preference(model_id, name, model_id.startswith("~") or bool(target), price_input),
    }


def blend_price(price_input: float | None, price_output: float | None) -> float | None:
    """USD per million tokens when three of four tokens are input tokens."""
    if price_input is None or price_output is None:
        return None
    return round((BLEND_INPUT_PER_OUTPUT * price_input + price_output) / (BLEND_INPUT_PER_OUTPUT + 1), 6)


def is_text_record(raw: Any) -> bool:
    """Whether the model takes text in and answers text out; a record that declares no modality counts as text."""
    if not isinstance(raw, dict):
        return False
    architecture = _dict(raw.get("architecture"))
    inputs = architecture.get("input_modalities") or []
    outputs = architecture.get("output_modalities") or []
    return (not outputs or "text" in outputs) and (not inputs or "text" in inputs)


def parse_openrouter_records(records: list[Any]) -> list[dict[str, Any]]:
    """Every record of the catalog that has an id, parsed; text models and image models alike."""
    return [row for row in (parse_openrouter_record(raw) for raw in records) if row is not None]


def public_row(row: dict[str, Any]) -> dict[str, Any]:
    """The row as it is written: without the keys the joins use, every source list in ``SOURCE_ORDER``."""
    public = {key: value for key, value in row.items() if not key.startswith("_")}
    for sources in public["provenance"].values():
        sources.sort(key=SOURCE_ORDER.index)
    return public


# --- models.dev ------------------------------------------------------------------------------------------------


def parse_modelsdev_catalog(raw: Any) -> list[dict[str, Any]]:
    """Flatten the models.dev catalog into one entry per model, trimmed to what the join reads."""
    entries: list[dict[str, Any]] = []
    if not isinstance(raw, dict):
        return entries
    for provider_id, provider in raw.items():
        models = provider.get("models") if isinstance(provider, dict) else None
        if not isinstance(models, dict):
            continue
        for model_id, model in models.items():
            if not isinstance(model, dict):
                continue
            limit = _dict(model.get("limit"))
            cost = _dict(model.get("cost"))
            entries.append(
                {
                    "provider": str(provider_id),
                    "id": str(model_id),
                    "name": _text(model.get("name")),
                    "canonical_model_id": _text(model.get("canonical_model_id")),
                    "release_date": _text(model.get("release_date")),
                    "knowledge": _text(model.get("knowledge")),
                    "open_weights": model.get("open_weights") if isinstance(model.get("open_weights"), bool) else None,
                    "limit": {"context": _positive_int(limit.get("context")), "output": _positive_int(limit.get("output"))},
                    "cost": {"input": _usd(cost.get("input")), "output": _usd(cost.get("output")), "cache_read": _usd(cost.get("cache_read"))},
                }
            )
    return entries


def _cite(row: dict[str, Any], field: str, source: str) -> None:
    """Say in the row's provenance that ``source`` gave ``field``; the sources stay in the order of ``SOURCE_ORDER``."""
    sources = row["provenance"][field]
    sources.append(source)
    sources.sort(key=SOURCE_ORDER.index)


def _preferred_entry(entries: list[dict[str, Any]], creator: str) -> dict[str, Any]:
    """The entry of the model's own provider when the catalog has it, else the first one by provider."""
    return sorted(entries, key=lambda entry: (entry["provider"] != creator, entry["provider"], entry["id"]))[0]


# models.dev lists OpenRouter's own catalog under this provider, keyed by OpenRouter's ids.
MIRROR_PROVIDER = "openrouter"
MODELSDEV_ROUTES = ("canonical", "mirror", "canonical_variant", "provider_name", "slug", "name", "ambiguous")


def _slug(model_id: str) -> str:
    """The part of an id after its provider: ``qwen4-max`` of ``alibaba/qwen4-max``."""
    return model_id.split("/", 1)[1] if "/" in model_id else model_id


def _specific(text: str) -> bool:
    """Whether a slug or a name is particular enough to mean one model: one short word without a digit or a dash
    (``auto``, ``fusion``) is shared by too many."""
    return len(text) >= 4 and (any(character.isdigit() for character in text) or "-" in text or " " in text)


def _disagree(entries: list[dict[str, Any]]) -> bool:
    """Whether the entries of one model give more than one release date, or more than one open-weights flag."""
    dates = {clean_release_date(entry["release_date"]) for entry in entries} - {None}
    flags = {entry["open_weights"] for entry in entries} - {None}
    return len(dates) > 1 or len(flags) > 1


def _agreeing_entry(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The entry to take among those of one model that several providers list, when they agree: a release date or an
    open-weights flag is given, and no two entries say different things about it. The catalog's copy of OpenRouter's
    own listing first, then an entry that says whether the weights are open. ``None`` when they disagree or say
    nothing."""
    if _disagree(entries) or not any(clean_release_date(entry["release_date"]) or isinstance(entry["open_weights"], bool) for entry in entries):
        return None
    return sorted(entries, key=lambda entry: (entry["provider"] != MIRROR_PROVIDER, entry["open_weights"] is None, entry["provider"], entry["id"]))[0]


class ModelsDevIndex:
    """The models.dev catalog, indexed by the ways a model of OpenRouter is found in it, in that order:

    1. by canonical id: ``canonical_model_id`` equals the id of the model at OpenRouter, its canonical slug, the slug of
       its alias target or its id without the ``:batch`` or ``:free`` suffix;
    2. by that id in the catalog's copy of OpenRouter's own listing (the provider ``openrouter``);
    3. by canonical id up to a dot or a dash;
    4. by provider and name, when the provider has exactly one model with that name;
    5. by the slug of a canonical id filed under another provider (OpenRouter writes ``qwen/`` where models.dev writes
       ``alibaba/``), when every model of that slug gives the same release date;
    6. by name under any provider, when every model of that name gives the same release date.
    """

    def __init__(self, entries: list[dict[str, Any]]) -> None:
        self.entries = entries
        self._by_canonical: dict[str, list[dict[str, Any]]] = {}
        self._by_canonical_loose: dict[str, list[dict[str, Any]]] = {}
        self._by_mirror: dict[str, list[dict[str, Any]]] = {}
        self._by_slug: dict[str, list[dict[str, Any]]] = {}
        self._by_name: dict[str, list[dict[str, Any]]] = {}
        self._by_provider_name: dict[str, dict[str, list[dict[str, Any]]]] = {}
        for entry in entries:
            canonical = entry["canonical_model_id"]
            if canonical:
                self._by_canonical.setdefault(canonical, []).append(entry)
                self._by_canonical_loose.setdefault(_canonical_key(canonical), []).append(entry)
                self._by_slug.setdefault(_slug(canonical).lower(), []).append(entry)
            if entry["provider"] == MIRROR_PROVIDER:
                self._by_mirror.setdefault(entry["id"], []).append(entry)
            name = normalize_name(entry["name"])
            if name:
                self._by_name.setdefault(name, []).append(entry)
                self._by_provider_name.setdefault(entry["provider"], {}).setdefault(name, []).append(entry)

    def lookup(self, row: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """Find the entry of a leaderboard row; the route says which of the ways found it (``none`` when none did,
        ``ambiguous`` when the catalog has the model more than once and its entries disagree)."""
        creator = row["creator"]
        lookup_ids = row["_lookup_ids"]
        name = normalize_name(row["name"])
        for model_id in lookup_ids:
            entries = self._by_canonical.get(model_id)
            if entries:
                return _preferred_entry(entries, creator), "canonical"
        for model_id in (row["id"].lstrip("~"), *lookup_ids):
            entries = self._by_mirror.get(model_id)
            if entries:
                return _preferred_entry(entries, creator), "mirror"
        for model_id in lookup_ids:
            entries = self._by_canonical_loose.get(_canonical_key(model_id))
            if entries:
                return _preferred_entry(entries, creator), "canonical_variant"
        candidates = self._by_provider_name.get(creator, {}).get(name, [])
        if len(candidates) == 1:
            return candidates[0], "provider_name"
        slug = _slug(lookup_ids[0]).lower()
        by_slug = self._by_slug.get(slug, []) if _specific(slug) else []
        by_name = self._by_name.get(name, []) if _specific(name) else []
        entry = _agreeing_entry(by_slug)
        if entry:
            return entry, "slug"
        entry = _agreeing_entry(by_name)
        if entry:
            return entry, "name"
        # ``ambiguous``: the catalog has the model and its entries disagree; ``none``: it has nothing to say.
        return None, "ambiguous" if len(candidates) > 1 or _disagree(by_slug) or _disagree(by_name) else "none"


def index_modelsdev(entries: list[dict[str, Any]]) -> ModelsDevIndex:
    return ModelsDevIndex(entries)


def join_modelsdev(row: dict[str, Any], index: ModelsDevIndex) -> str:
    """Fill a row with what models.dev says of its model: release date and open-weights flag; the knowledge cutoff, the
    prices and the limits only where OpenRouter gave none. Returns the route the entry was found by."""
    entry, route = index.lookup(row)
    row["_modelsdev_route"] = route
    if entry is None:
        return route
    release_date = clean_release_date(entry["release_date"])
    if release_date:
        row["release_date"] = release_date
        _cite(row, "release_date", "modelsdev")
    if isinstance(entry["open_weights"], bool):
        row["open_weights"] = row["open_weights"] or entry["open_weights"]
        _cite(row, "open_weights", "modelsdev")
    if row["knowledge_cutoff"] is None and entry["knowledge"]:
        row["knowledge_cutoff"] = entry["knowledge"]
        _cite(row, "knowledge_cutoff", "modelsdev")
    cost = entry["cost"]
    filled = False
    for field, key in (("price_input_per_1m", "input"), ("price_output_per_1m", "output"), ("price_cache_read_per_1m", "cache_read")):
        if row[field] is None and cost.get(key) is not None:
            row[field] = cost[key]
            filled = True
    if filled:
        _cite(row, "price", "modelsdev")
    if row["price_blended_3_to_1"] is None:
        row["price_blended_3_to_1"] = blend_price(row["price_input_per_1m"], row["price_output_per_1m"])
    limit = entry["limit"]
    for field, key in (("context_length", "context"), ("max_output_tokens", "output")):
        if row[field] is None and limit.get(key) is not None:
            row[field] = limit[key]
            _cite(row, field, "modelsdev")
    return route


def build_text_rows(records: list[Any], index: ModelsDevIndex) -> list[dict[str, Any]]:
    """The rows of the leaderboard: the text models of the catalog, each joined with models.dev."""
    rows = [row for row in parse_openrouter_records(records) if row["_is_text"]]
    for row in rows:
        join_modelsdev(row, index)
    return rows


# --- Arena -----------------------------------------------------------------------------------------------------


def _arena_preference(entry: dict[str, Any]) -> tuple[int, bool, str]:
    """Lower is the entry to keep when the board lists a model twice: the one with more votes, then the plain name."""
    return (-entry["vote_count"], bool(_GROUP.search(entry["model_name"])), entry["model_name"])


def _arena_category(entry: dict[str, Any]) -> dict[str, Any]:
    return {"rating": entry["rating"], "votes": entry["vote_count"], "rank": entry["rank"], "model_name": entry["model_name"]}


def parse_arena_page(page: Any, category: str) -> list[dict[str, Any]]:
    """The rows of one category in a page of the Arena dataset; rows without a name, a rating or a rank are dropped."""
    rows: list[dict[str, Any]] = []
    items = page.get("rows") if isinstance(page, dict) else None
    if not isinstance(items, list):
        return rows
    for item in items:
        raw = item.get("row") if isinstance(item, dict) else None
        if not isinstance(raw, dict) or raw.get("category") != category:
            continue
        model_name = _text(raw.get("model_name"))
        rating = _float(raw.get("rating"))
        rank = _int(raw.get("rank"))
        if not model_name or rating is None or rank is None:
            continue
        rows.append(
            {
                "model_name": model_name,
                "organization": _text(raw.get("organization")),
                "license": _text(raw.get("license")),
                "rating": rating,
                "vote_count": _int(raw.get("vote_count")) or 0,
                "rank": rank,
                "category": category,
                "leaderboard_publish_date": _text(raw.get("leaderboard_publish_date")),
            }
        )
    return rows


def _index_by_key(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Map every name a record of OpenRouter answers to, to the record to keep among those that share it.

    A name answers first as it is; a loose name (``loose_name``) answers only where no record has that name as it is.
    """
    index: dict[str, dict[str, Any]] = {}
    loose: dict[str, dict[str, Any]] = {}
    for row in rows:
        for key in row["_keys"]:
            current = index.get(key)
            if current is None or row["_preference"] < current["_preference"]:
                index[key] = row
    for row in rows:
        for key in row["_loose_keys"]:
            current = loose.get(key)
            if key not in index and (current is None or row["_preference"] < current["_preference"]):
                loose[key] = row
    index.update(loose)
    return index


def _arena_keys(model_name: Any, organization: Any = None) -> list[str]:
    """The names an entry of the Arena is looked up by, the most precise first: as it is, then loose.

    On the image board (``organization`` given) a name in square brackets is a variant and stays: «FLUX.2 [max] [bfl]»
    is looked up as «flux 2 max» there, the last bracket repeating the organization, and as nothing else.
    """
    variants = [_tokens(model_name)]
    if organization is not None and _SQUARE.search(str(model_name or "")):
        kept = _tokens(model_name, keep_square=True)
        owner = normalize_name(organization)
        while kept and owner and kept[-1] == owner:
            kept.pop()
        variants = [kept] if kept else []
    keys: list[str] = []
    for tokens in variants:
        for key in (" ".join(tokens), " ".join(_loose(tokens))):
            if key and key not in keys:
                keys.append(key)
    return keys


def _find(index: dict[str, dict[str, Any]], model_name: Any, organization: Any = None) -> dict[str, Any] | None:
    """The record of OpenRouter that an entry of the Arena names, or ``None`` when it names none."""
    return next((index[key] for key in _arena_keys(model_name, organization) if key in index), None)


def _warn_when_the_names_stop_joining(board: str, config: str, entries: int, misses: list[str]) -> None:
    """One WARNING when, of ``entries`` entries of ``board``, all but ``misses`` are fewer than ``ARENA_MATCH_FLOOR[config]``.

    The names are public and few: the first ones that join nothing go into the message, so the log says what changed.
    """
    if not entries or entries - len(misses) >= ARENA_MATCH_FLOOR[config] * entries:
        return
    shown = ", ".join(misses[:12]) + ("…" if len(misses) > 12 else "")
    logger.warning(
        f"{board}: only {entries - len(misses)} of {entries} entries name a model of OpenRouter, under the {ARENA_MATCH_FLOOR[config]:.0%} floor; the sources may write their names otherwise now. Names that join nothing: {shown}"
    )


def join_arena(rows: list[dict[str, Any]], arena: dict[str, list[dict[str, Any]]]) -> dict[str, int]:
    """Give each row its rating on every Arena board that names it.

    When several entries of a board name the same model, the one with more votes is kept. Returns, per board, its
    number of entries and how many of them name a model of OpenRouter.
    """
    index = _index_by_key(rows)
    ratings: dict[str, dict[str, dict[str, Any]]] = {}
    coverage: dict[str, int] = {}
    for category, entries in arena.items():
        kept: dict[str, dict[str, Any]] = {}
        matched = 0
        misses: list[str] = []
        for entry in entries:
            target = _find(index, entry["model_name"])
            if target is None:
                if entry["model_name"] not in misses:
                    misses.append(entry["model_name"])
                logger.debug(f"Arena {category}: {entry['model_name']} names no model of OpenRouter.")
                continue
            matched += 1
            current = kept.get(target["id"])
            if current is None or _arena_preference(entry) < _arena_preference(current):
                kept[target["id"]] = entry
        for model_id, entry in kept.items():
            ratings.setdefault(model_id, {})[category] = _arena_category(entry)
        coverage[f"arena_{category}_rows"] = len(entries)
        coverage[f"arena_{category}_matched"] = matched
        _warn_when_the_names_stop_joining(f"Arena {ARENA_TEXT_CONFIG}/{category}", ARENA_TEXT_CONFIG, len(entries), misses)
    for row in rows:
        row["arena"] = ratings.get(row["id"]) or None
        row["provenance"]["arena"] = ["lmarena"] if row["arena"] else []
    return coverage


def build_image_board(arena_rows: list[dict[str, Any]], records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ``text_to_image`` board in the order of its ranks, each model with the price per image OpenRouter charges
    when it routes the model and bills it per image."""
    index = _index_by_key([row for row in records if row["_makes_images"]])
    board: list[dict[str, Any]] = []
    for entry in sorted(arena_rows, key=lambda entry: (entry["rank"], entry["model_name"])):
        record = _find(index, entry["model_name"], entry["organization"])
        board.append(
            {
                "model_name": entry["model_name"],
                "organization": entry["organization"],
                "license": entry["license"],
                "rating": entry["rating"],
                "votes": entry["vote_count"],
                "rank": entry["rank"],
                "price_per_image": record["price_per_image"] if record else None,
                "openrouter_id": record["id"] if record else None,
                "leaderboard_publish_date": entry["leaderboard_publish_date"],
            }
        )
    return board


def build_scores(arena: dict[str, list[dict[str, Any]]], records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per model of the text boards, with its rating in each category it is on.

    The entries of the overall board come first in its order; the models that are only on the coding or the math board
    follow, by their best rank.
    """
    index = _index_by_key([row for row in records if row["_is_text"]])
    entries: dict[str, dict[str, Any]] = {}
    for category, rows in arena.items():
        for row in rows:
            entry = entries.get(row["model_name"])
            if entry is None:
                record = _find(index, row["model_name"])
                entry = entries[row["model_name"]] = {
                    "model": row["model_name"],
                    "organization": row["organization"],
                    "license": row["license"],
                    "rating": None,
                    "votes": None,
                    "rank": None,
                    "categories": {},
                    "leaderboard_publish_date": row["leaderboard_publish_date"],
                    "openrouter_id": record["id"] if record else None,
                }
            entry["categories"][category] = _arena_category(row)
            if row["leaderboard_publish_date"] and (not entry["leaderboard_publish_date"] or row["leaderboard_publish_date"] > entry["leaderboard_publish_date"]):
                entry["leaderboard_publish_date"] = row["leaderboard_publish_date"]
            overall = entry["categories"].get("overall")
            if overall:
                entry.update(rating=overall["rating"], votes=overall["votes"], rank=overall["rank"])

    def order(entry: dict[str, Any]) -> tuple[int, int, str]:
        overall = entry["categories"].get("overall")
        if overall:
            return (0, overall["rank"], entry["model"])
        return (1, min(category["rank"] for category in entry["categories"].values()), entry["model"])

    return sorted(entries.values(), key=order)


# --- envelopes -------------------------------------------------------------------------------------------------


def _sources_of(used: list[str]) -> dict[str, dict[str, str]]:
    return {key: dict(SOURCES[key]) for key in SOURCE_ORDER if key in used}


def build_leaderboard_envelope(rows: list[dict[str, Any]], used_sources: list[str], stats: dict[str, int], fetched_at: str) -> dict[str, Any]:
    """``model_leaderboard_latest.json``: the rows, what the run counted, the sources that gave something. Validated
    against ``ModelLeaderboardEnvelopeModel``; a ``ValidationError`` says the rows do not hold."""
    envelope = ModelLeaderboardEnvelopeModel.model_validate(
        {
            "sources": _sources_of(used_sources),
            "fetched_at": fetched_at,
            "count": len(rows),
            "stats": dict(stats),
            "models": [ModelLeaderboardRowModel.model_validate(public_row(row)) for row in rows],
        }
    )
    return envelope.model_dump()


def _board_dates(entries: list[dict[str, Any]]) -> str | None:
    dates = [entry["leaderboard_publish_date"] for entry in entries if entry.get("leaderboard_publish_date")]
    return max(dates) if dates else None


def build_scores_envelope(scores: list[dict[str, Any]], board_size: int | None, has_openrouter: bool, fetched_at: str) -> dict[str, Any]:
    """``llm_leaderboard.json``: the text board of LMArena, validated against ``LlmLeaderboardEnvelopeModel``."""
    envelope = LlmLeaderboardEnvelopeModel.model_validate(
        {
            "source": "lmarena_text",
            "sources": _sources_of(["lmarena", "openrouter"] if has_openrouter else ["lmarena"]),
            "fetched_at": fetched_at,
            "category": ARENA_TEXT_CONFIG,
            "leaderboard_publish_date": _board_dates(scores),
            "board_size": board_size,
            "count": len(scores),
            "field_sources": {"openrouter_id": "openrouter"} if has_openrouter else {},
            "scores": [ArenaTextEntryModel.model_validate(score) for score in scores],
        }
    )
    return envelope.model_dump()


def build_image_envelope(board: list[dict[str, Any]], board_size: int | None, has_openrouter: bool, fetched_at: str) -> dict[str, Any]:
    """``arena_image_latest.json``: the ``text_to_image`` board of LMArena, validated against ``ArenaImageEnvelopeModel``."""
    envelope = ArenaImageEnvelopeModel.model_validate(
        {
            "source": "lmarena_text_to_image",
            "sources": _sources_of(["lmarena", "openrouter"] if has_openrouter else ["lmarena"]),
            "fetched_at": fetched_at,
            "category": ARENA_IMAGE_CONFIG,
            "leaderboard_publish_date": _board_dates(board),
            "board_size": board_size,
            "count": len(board),
            "field_sources": {"price_per_image": "openrouter", "openrouter_id": "openrouter"} if has_openrouter else {},
            "models": [ArenaImageEntryModel.model_validate(entry) for entry in board],
        }
    )
    return envelope.model_dump()


def leaderboard_stats(records: list[Any], parsed: list[dict[str, Any]], rows: list[dict[str, Any]], coverage: dict[str, int], entries: list[dict[str, Any]] | None, reused: bool) -> dict[str, int]:
    """What the run counted: records kept and dropped per source, how each join went, and how many rows carry each field."""
    stats = {
        "openrouter_records": len(records),
        "dropped_without_id": len(records) - len(parsed),
        "dropped_not_text": len(parsed) - len(rows),
        "text_rows": len(rows),
    }
    if entries is not None:
        stats["modelsdev_entries"] = len(entries)
    stats["modelsdev_reused"] = int(reused)
    if entries:
        routes = Counter(row["_modelsdev_route"] for row in rows)
        stats["modelsdev_joined"] = len(rows) - routes.get("none", 0) - routes.get("ambiguous", 0)
        stats["modelsdev_not_joined"] = len(rows) - stats["modelsdev_joined"]
        for route in MODELSDEV_ROUTES:
            stats[f"modelsdev_route_{route}"] = routes.get(route, 0)
    stats.update(coverage)
    stats["rows_with_intelligence_index"] = sum(1 for row in rows if row["intelligence_index"] is not None)
    stats["rows_with_arena"] = sum(1 for row in rows if row["arena"])
    stats["rows_with_price"] = sum(1 for row in rows if row["price_input_per_1m"] is not None)
    stats["rows_with_release_date"] = sum(1 for row in rows if row["release_date"])
    stats["rows_open_weights"] = sum(1 for row in rows if row["open_weights"])
    return stats


# --- fetching --------------------------------------------------------------------------------------------------


def _get(url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None, timeout: float = REQUEST_TIMEOUT) -> _Reply:
    """One GET with the ETL's user agent, about a second after the previous request.

    Raises:
        requests.RequestException: whatever the network answers.
    """
    global _LAST_REQUEST_AT
    wait = REQUEST_PAUSE - (time.monotonic() - _LAST_REQUEST_AT)
    if _LAST_REQUEST_AT and wait > 0:
        time.sleep(wait)
    started = time.monotonic()
    try:
        response = requests.get(url, params=params, headers={"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}, timeout=timeout)
    finally:
        _LAST_REQUEST_AT = time.monotonic()
    return _Reply(response.status_code, dict(response.headers), response.content, time.monotonic() - started, response.url)


def _fetch_json(
    url: str,
    label: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = REQUEST_TIMEOUT,
    accepted: tuple[int, ...] = (200,),
    budget: float | None = None,
) -> _Json | None:
    """GET a JSON document; ``None`` when the source failed, after exactly one WARNING.

    A 4xx is final: asked once. A timeout, a connection error, a 5xx or a body that is not JSON gets one more attempt
    after a pause. A status of ``accepted`` other than 200 comes back with an empty body.

    ``budget`` caps the source as a whole, attempts and pauses included: no attempt outlives it and none starts once
    it is spent, so a first attempt that hangs gets no second one.

    A WARNING names the source by ``label``, never by its address: an address can carry a credential (T-410).
    """
    deadline = time.monotonic() + budget if budget is not None else None
    failure = ""
    attempts = 0
    for attempt in (1, 2):
        left = budget if attempt == 1 else (deadline - time.monotonic() if deadline is not None else None)  # the first attempt has the budget whole, without reading the clock again
        if left is not None and left <= 0:
            break
        if attempt == 2:
            time.sleep(RETRY_PAUSE if left is None else min(RETRY_PAUSE, left))
            left = deadline - time.monotonic() if deadline is not None else None
            if left is not None and left <= 0:
                break
        attempts = attempt
        try:
            reply = _get(url, params=params, headers=headers, timeout=timeout if left is None else min(timeout, left))
        except requests.RequestException as error:
            failure = type(error).__name__
        else:
            logger.info(f"{label}: GET {reply.url} -> {reply.status} ({len(reply.body):,} B, {reply.elapsed:.2f} s)")
            if reply.status in accepted:
                if reply.status != 200:
                    return _Json(reply.status, reply.headers, None, reply.url)
                try:
                    return _Json(reply.status, reply.headers, json.loads(reply.body.decode("utf-8")), reply.url)
                except (UnicodeDecodeError, ValueError):
                    failure = "a body that is not JSON"
            elif 400 <= reply.status < 500:
                logger.warning(f"{label}: HTTP {reply.status}; a 4xx is final, so it is not asked again.")
                return None
            else:
                failure = f"HTTP {reply.status}"
    if attempts < 2 and budget is not None:
        logger.warning(f"{label}: failed once ({failure}) and used up the {budget:.0f} s a table may cost, so it is not asked again; the run goes on without what it gives.")
    else:
        logger.warning(f"{label}: failed twice ({failure}); the run goes on without what it gives.")
    return None


def fetch_openrouter() -> list[Any] | None:
    """The catalog of OpenRouter in one request: the models that answer text and those that make images."""
    reply = _fetch_json(OPENROUTER_URL, "OpenRouter", params={"output_modalities": "text,image"}, timeout=OPENROUTER_TIMEOUT)
    if reply is None:
        return None
    data = _dict(reply.body).get("data")
    if not isinstance(data, list) or not data:
        logger.warning(f"OpenRouter: the answer holds no model record ({_shape(reply.body)}); the run goes on without it.")
        return None
    logger.info(f"OpenRouter: {len(data)} records.")
    return data


def _read_modelsdev_cache(data_dir: Path) -> dict[str, Any] | None:
    path = data_dir / MODELSDEV_CACHE
    if not path.exists():
        return None
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning(f"Could not read {MODELSDEV_CACHE}; models.dev is asked for without an ETag.")
        return None
    if not isinstance(cache, dict) or not isinstance(cache.get("entries"), list):
        return None
    return cache


def fetch_modelsdev(data_dir: Path | None = None) -> tuple[list[dict[str, Any]] | None, bool]:
    """The models.dev catalog, and whether it is the one a previous run cached.

    The catalog is asked for with the ETag of the previous run: a 304 keeps the cached copy. When the source fails and
    a copy is cached, that copy serves again.
    """
    folder = data_dir if data_dir is not None else get_data_dir()
    cache = _read_modelsdev_cache(folder)
    etag = cache.get("etag") if cache else None
    reply = _fetch_json(MODELSDEV_URL, "models.dev", headers={"If-None-Match": etag} if etag else None, timeout=MODELSDEV_TIMEOUT, accepted=(200, 304))
    if reply is None:
        if cache and cache.get("entries"):
            logger.info("models.dev failed, but the catalog of a previous run is cached: it serves again.")
            return cache["entries"], True
        return None, False
    if reply.status == 304:
        if cache and cache.get("entries"):
            logger.info(f"models.dev is unchanged since the previous run (304, cached on {cache.get('fetched_at')}): the cached catalog serves again.")
            return cache["entries"], True
        logger.warning("models.dev answered 304 but no catalog is cached; the run goes on without it.")
        return None, False
    entries = parse_modelsdev_catalog(reply.body)
    if not entries:
        logger.warning(f"models.dev: the answer holds no model ({_shape(reply.body)}); the run goes on without it.")
        return None, False
    fetched_at = datetime.now(UTC).isoformat()
    new_etag = _header(reply.headers, "etag")
    if new_etag:
        _write_json(folder / MODELSDEV_CACHE, {"etag": new_etag, "fetched_at": fetched_at, "entries": entries})
    logger.info(f"models.dev: {len(entries)} entries" + (f" (ETag {new_etag})." if new_etag else " without an ETag, so nothing is cached."))
    return entries, False


def fetch_arena(category: str, config: str = ARENA_TEXT_CONFIG) -> ArenaPage | None:
    """The first page of one category of an Arena board, asked for at most ``ARENA_TABLE_BUDGET`` seconds."""
    label = f"LMArena {config}/{category}"
    params = {"dataset": LMARENA_DATASET, "config": config, "split": "latest", "where": f"\"category\"='{category}'", "offset": 0, "length": ARENA_PAGE_SIZE}
    reply = _fetch_json(LMARENA_URL, label, params=params, timeout=ARENA_TIMEOUT, budget=ARENA_TABLE_BUDGET)
    if reply is None:
        return None
    rows = parse_arena_page(reply.body, category)
    if not rows:
        logger.warning(f"{label}: the page holds no row of the category ({_shape(reply.body)}); the run goes on without it.")
        return None
    size = _positive_int(_dict(reply.body).get("num_rows_total"))
    logger.info(f"{label}: {len(rows)} rows" + (f" of a board of {size}." if size else "."))
    return ArenaPage(rows, size)


# --- writing and running ---------------------------------------------------------------------------------------


def _write_json(path: Path, data: dict[str, Any]) -> None:
    """Write ``data`` as JSON to ``path``, whole or not at all."""
    write_json_whole(path, data)


def save_json(data: dict[str, Any], filename: str) -> Path:
    """Write ``data`` to ``data/benchmarks/<filename>`` and return the path."""
    out_path = get_data_dir() / filename
    _write_json(out_path, data)
    logger.info(f"Saved {filename} to {out_path}")
    return out_path


def run() -> int:
    """Fetch the three sources and write the three files, each as soon as its own sources are in.

    Returns:
        0 when at least one file was written, 1 when nothing could be written.
    """
    logger.info("Starting the keyless model leaderboard...")
    data_dir = get_data_dir()
    fetched_at = datetime.now(UTC).isoformat()
    written: list[str] = []
    not_written: list[str] = []

    # OpenRouter feeds all three files: one request for the whole catalog.
    records = fetch_openrouter()
    parsed = parse_openrouter_records(records or [])
    text_rows = [row for row in parsed if row["_is_text"]]

    # The image board needs two sources: it is written as soon as both are in.
    image_page = fetch_arena("overall", ARENA_IMAGE_CONFIG)
    if image_page is None:
        not_written.append(OUTPUT_IMAGE)
    else:
        board = build_image_board(image_page.rows, parsed)
        save_json(build_image_envelope(board, image_page.size, records is not None, fetched_at), OUTPUT_IMAGE)
        written.append(OUTPUT_IMAGE)
        if records is not None:  # without the catalog no name can join: the OpenRouter warning already said it
            _warn_when_the_names_stop_joining(f"Arena {ARENA_IMAGE_CONFIG}/overall", ARENA_IMAGE_CONFIG, len(board), [entry["model_name"] for entry in board if entry["openrouter_id"] is None])

    # models.dev and the three text boards feed the two leaderboards.
    entries, reused = fetch_modelsdev(data_dir)
    index = index_modelsdev(entries or [])
    for row in text_rows:
        join_modelsdev(row, index)
    boards: dict[str, ArenaPage] = {}
    for category in ARENA_TEXT_CATEGORIES:
        page = fetch_arena(category)
        if page is not None:
            boards[category] = page
    arena = {category: page.rows for category, page in boards.items()}
    if not arena:
        not_written.append(OUTPUT_LLM_LEADERBOARD)
    else:
        overall_size = boards["overall"].size if "overall" in boards else None
        save_json(build_scores_envelope(build_scores(arena, text_rows), overall_size, records is not None, fetched_at), OUTPUT_LLM_LEADERBOARD)
        written.append(OUTPUT_LLM_LEADERBOARD)

    if records is None:
        not_written.append(OUTPUT_LEADERBOARD)
    else:
        coverage = join_arena(text_rows, arena)
        used = ["openrouter"] + (["modelsdev"] if entries else []) + (["lmarena"] if arena else [])
        save_json(build_leaderboard_envelope(text_rows, used, leaderboard_stats(records, parsed, text_rows, coverage, entries, reused), fetched_at), OUTPUT_LEADERBOARD)
        written.append(OUTPUT_LEADERBOARD)

    if not written:
        logger.error(f"Nothing was written: every source failed ({', '.join(not_written)}).")
        return 1
    logger.info(f"Done: wrote {', '.join(written)}" + (f"; not written, their sources failed: {', '.join(not_written)}." if not_written else "."))
    return 0


def main() -> None:
    """Run the ETL and exit with its code."""
    raise SystemExit(run())


if __name__ == "__main__":
    main()
