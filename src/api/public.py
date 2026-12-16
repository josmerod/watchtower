"""Read-only public API endpoints for LAN automation consumers (e.g. n8n).

Exposes curated Watchtower outputs — crypto markets, the technology radar
merge, data freshness and the calls and grants of the Spanish public aid
portals — as stable JSON envelopes. The module is
intentionally dependency-light: data files are read straight from the project
``data/`` directory and the radar source list is replicated from
``src/web/dashboard/components/tech_radar_tab.py`` (RADAR_SOURCES) so the API
never imports Dash modules. The data root is resolved through
:func:`_get_data_dir`, which tests monkeypatch to point at ``tmp_path``.
"""

import json
import unicodedata
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, cast
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from src.api.models import MarketsResponse, RadarItem, RadarResponse
from src.models.spanish_public_aid import BDNS_ATTRIBUTION, BDNS_LEGAL_NOTICE_URL, AidKind, AidTerritory
from src.utils.datetime_utils import sortable_date
from src.utils.file_system import get_project_root
from src.utils.logging import get_logger

logger = get_logger(__name__)

public_router = APIRouter(tags=["public"])

# Relative to the project data/ directory.
MARKETS_FILE = "markets/coingecko_latest.json"
FRESHNESS_FILE = "watchers/data_freshness/freshness_latest.json"
DIGEST_FILE = "insights/digest_latest.json"
SECURITY_FILE = "security/security_latest.json"
VALENCIA_EVENTS_FILE = "valencia_events/valencia_events.json"

# Spanish public aid (T-142, T-216): one file per portal, each written by its own ETL. The same registry as
# SPANISH_AID_SOURCES_CONFIG in src/services/data_loader.py, replicated here because that module imports Dash;
# Tests/etl/test_portal_base.py fails when the two drift apart.
AID_FILE_DIR = "spanish_public_aid/output"
AID_SOURCES: list[dict[str, str]] = [
    {"key": "espana_convocatorias", "file": "bdns_convocatorias_latest.json", "territory": "espana"},
    {"key": "espana_concesiones", "file": "bdns_concesiones_latest.json", "territory": "espana"},
    {"key": "gva_oberta", "file": "spanish_public_aid_comunidad_valenciana_latest.json", "territory": "comunidad_valenciana"},
    {"key": "gva_convocatorias", "file": "spanish_public_aid_gva_convocatorias_latest.json", "territory": "comunidad_valenciana"},
    {"key": "labora", "file": "spanish_public_aid_labora_latest.json", "territory": "comunidad_valenciana"},
    {"key": "valencia", "file": "spanish_public_aid_valencia_latest.json", "territory": "valencia"},
    {"key": "godella", "file": "spanish_public_aid_godella_latest.json", "territory": "godella"},
    {"key": "burjassot", "file": "spanish_public_aid_burjassot_latest.json", "territory": "burjassot"},
]
# What a free-text search of the aid records covers.
AID_SEARCH_FIELDS = ("title", "summary", "beneficiary", "beneficiary_id", "organizing_body", "region", "source_name", "status", "bdns_id")

# Radar source files, mirroring RADAR_SOURCES in
# src/web/dashboard/components/tech_radar_tab.py (paths + categories only;
# labels/icons are a display concern). Replicated here on purpose so the API
# does not depend on Dash modules.
RADAR_SOURCES: list[dict[str, Any]] = [
    {"key": "google_ai", "files": ["news/google_ai_blog_latest.json"], "category": "AI"},
    {"key": "verge_ai", "files": ["news/verge_ai_latest.json"], "category": "AI"},
    {"key": "ollama", "files": ["ai_platforms/ollama_library_latest.json"], "category": "Local LLM"},
    {"key": "replicate_trending", "files": ["ai_platforms/replicate_trending_latest.json"], "category": "AI"},
    {"key": "kdnuggets", "files": ["kdnuggets/kdnuggets.json"], "category": "Data Science"},
    {"key": "cloud_updates", "files": ["cloud_updates/cloud_updates_latest.json"], "category": "Cloud"},
    {"key": "azure_blog", "files": ["news/azure_blog_latest.json"], "category": "Cloud"},
    {"key": "selfhosted", "files": ["selfhosted/selfhosted_latest.json"], "category": "Self-Hosting"},
    {
        "key": "reddit_pulse",
        "files": ["reddit_unified/SelfHosted_latest.json", "reddit_unified/homelab_latest.json"],
        "category": "Self-Hosting",
    },
    {"key": "unraid_forums", "files": ["news/unraid_forums_latest.json"], "category": "Self-Hosting"},
    {"key": "lemmy", "files": ["news/lemmy_latest.json"], "category": "Self-Hosting"},
    {"key": "infoq", "files": ["infoq/infoq_news.json"], "category": "Engineering"},
    {"key": "thenewstack", "files": ["thenewstack/thenewstack_news.json"], "category": "Cloud-Native"},
    {"key": "phoronix", "files": ["news/phoronix_latest.json"], "category": "Linux/Hardware"},
    {"key": "servethehome", "files": ["news/servethehome_latest.json"], "category": "Linux/Hardware"},
    {"key": "changelog", "files": ["changelog/changelog_news.json"], "category": "Open Source"},
    {"key": "github_trending", "files": ["github/github_trending_latest.json"], "category": "Open Source"},
    {"key": "producthunt", "files": ["news/producthunt_radar_latest.json"], "category": "Products"},
    {"key": "hn_frontpage", "files": ["news/hn_frontpage_latest.json"], "category": "Discussion"},
    {"key": "lobsters", "files": ["news/lobsters_latest.json"], "category": "Engineering"},
    {"key": "wired", "files": ["news/wired_latest.json"], "category": "Tech Media"},
    {"key": "mit_techreview", "files": ["news/mit_techreview_latest.json"], "category": "Emerging Tech"},
    {"key": "xataka", "files": ["news/xataka_latest.json"], "category": "Tech Media ES"},
    {"key": "mi_stack", "files": ["github/stack_releases_latest.json"], "category": "Mi Stack"},
]

RADAR_DEFAULT_LIMIT = 200


def _get_data_dir() -> Path:
    """Resolve the project ``data/`` directory (injectable for tests).

    Returns:
        Absolute path to the data directory.
    """
    return Path(get_project_root()) / "data"


def _read_json_file(path: Path) -> Any:
    """Read and parse a JSON file from disk.

    Args:
        path: Absolute file path.

    Returns:
        The parsed JSON payload.
    """
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _not_found(message: str) -> JSONResponse:
    """Build a 404 response with an ``{"error": ...}`` body and no-store cache."""
    return JSONResponse(status_code=404, content={"error": message}, headers={"Cache-Control": "no-store"})


def _file_mtime_iso(path: Path) -> str | None:
    """Last-modified timestamp of a file as UTC ISO 8601, or None."""
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat()
    except OSError:
        return None


def _coerce_item_list(raw: Any) -> list[Any]:
    """Coerce heterogeneous ETL payloads into a flat list of entries."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("items", "articles", "coins"):
            candidate = raw.get(key)
            if isinstance(candidate, list):
                return candidate
    return []


def _max_generated_at(items: list[dict[str, Any]], keys: tuple[str, ...]) -> str | None:
    """Newest parseable timestamp among ``keys`` across items, or None."""
    best: tuple[float, str] | None = None
    for item in items:
        for key in keys:
            raw = item.get(key)
            if not raw:
                continue
            epoch = sortable_date(raw)
            if epoch > 0 and (best is None or epoch > best[0]):
                best = (epoch, str(raw))
    return best[1] if best else None


@public_router.get("/markets", response_model=MarketsResponse)
async def get_markets(response: Response, limit: int = Query(RADAR_DEFAULT_LIMIT, ge=1, le=500, description="Max items to return")):
    """Get top crypto market quotes (CoinGecko snapshot).

    Reads ``data/markets/coingecko_latest.json`` and returns the stored coin
    list as-is (malformed entries are skipped).
    """
    path = _get_data_dir() / MARKETS_FILE
    if not path.is_file():
        return _not_found(f"Market data file not found: {MARKETS_FILE}")
    try:
        raw = _read_json_file(path)
        entries = [e for e in _coerce_item_list(raw) if isinstance(e, dict) and e]
        generated_at = _max_generated_at(entries, ("fetched_at", "generated_at")) or _file_mtime_iso(path)
        items = entries[:limit]
        response.headers["Cache-Control"] = "no-store"
        return MarketsResponse(generated_at=generated_at, count=len(items), items=items)
    except (OSError, json.JSONDecodeError, ValueError, TypeError, ValidationError) as e:
        logger.error(f"Error fetching markets: {e}")
        raise HTTPException(status_code=500, detail=str(e)) from e


@public_router.get("/radar", response_model=RadarResponse)
async def get_radar(response: Response, limit: int = Query(RADAR_DEFAULT_LIMIT, ge=1, le=500, description="Max items to return")):
    """Get the merged technology-radar feed (newest first).

    Merges the same source files as the dashboard's Tech Radar tab: per-source
    de-duplication on ``link``/``url``/``title``, ``published`` falling back to
    ``published_at``/``fetched_at``, date-descending order. Each item carries
    ``{title, link, source, published, category}`` where ``source`` is the
    stable radar source key (e.g. ``google_ai``).
    """
    data_dir = _get_data_dir()
    found_any_file = False
    newest_mtime: str | None = None
    rows: list[tuple[float, dict[str, Any]]] = []
    for source in RADAR_SOURCES:
        articles: list[dict[str, Any]] = []
        seen: set[str] = set()
        for file_rel in source["files"]:
            path = data_dir / file_rel
            if not path.is_file():
                continue
            found_any_file = True
            try:
                raw = _read_json_file(path)
            except (OSError, json.JSONDecodeError, ValueError) as e:
                logger.warning(f"Skipping unreadable radar file {file_rel}: {e}")
                continue
            mtime = _file_mtime_iso(path)
            if mtime and (newest_mtime is None or mtime > newest_mtime):
                newest_mtime = mtime
            for entry in raw if isinstance(raw, list) else []:
                if not isinstance(entry, dict):
                    continue
                key = entry.get("link") or entry.get("url") or entry.get("title") or ""
                if key and key in seen:
                    continue
                if key:
                    seen.add(key)
                articles.append(entry)
        for entry in articles:
            title = entry.get("title")
            if not title:
                continue
            published = entry.get("published") or entry.get("published_at") or entry.get("fetched_at") or ""
            link = entry.get("link") or entry.get("url")
            item = {
                "title": str(title),
                "link": str(link) if link else None,
                "source": source["key"],
                "published": str(published),
                "category": source["category"],
            }
            rows.append((sortable_date(published), item))
    if not found_any_file:
        return _not_found("No tech radar data files found. Run the ETL pipelines first.")
    rows.sort(key=lambda row: row[0], reverse=True)
    items = [item for _, item in rows[:limit]]
    response.headers["Cache-Control"] = "no-store"
    return RadarResponse(generated_at=newest_mtime, count=len(items), items=cast("list[RadarItem]", items))


@public_router.get("/freshness")
async def get_freshness(response: Response):
    """Get the data-freshness summary plus a convenience ``stale_sources`` list.

    Reads ``data/watchers/data_freshness/freshness_latest.json`` and returns
    the stored summary as-is; ``stale_sources`` lists every source record whose
    status is not ``fresh`` (i.e. ``stale`` or ``critical``).
    """
    path = _get_data_dir() / FRESHNESS_FILE
    if not path.is_file():
        return _not_found(f"Freshness data file not found: {FRESHNESS_FILE}")
    try:
        summary = _read_json_file(path)
        if not isinstance(summary, dict):
            raise ValueError(f"Unexpected freshness payload type: {type(summary).__name__}")
        sources = summary.get("sources")
        stale_sources = [s for s in sources if isinstance(s, dict) and s.get("status") != "fresh"] if isinstance(sources, list) else []
        response.headers["Cache-Control"] = "no-store"
        return {**summary, "stale_sources": stale_sources}
    except (OSError, json.JSONDecodeError, ValueError, TypeError, ValidationError) as e:
        logger.error(f"Error fetching freshness: {e}")
        raise HTTPException(status_code=500, detail=str(e)) from e


@public_router.get("/digest")
async def get_digest(response: Response):
    """Get the compiled weekly digest (terms, radar picks, movers).

    Reads ``data/insights/digest_latest.json`` (produced by the weekly-digest
    ETL from local files) and returns the stored summary as-is.
    """
    path = _get_data_dir() / DIGEST_FILE
    if not path.is_file():
        return _not_found(f"Digest data file not found: {DIGEST_FILE}")
    try:
        digest = _read_json_file(path)
        if not isinstance(digest, dict):
            raise ValueError(f"Unexpected digest payload type: {type(digest).__name__}")
        response.headers["Cache-Control"] = "no-store"
        return digest
    except (OSError, json.JSONDecodeError, ValueError, TypeError, ValidationError) as e:
        logger.error(f"Error fetching digest: {e}")
        raise HTTPException(status_code=500, detail=str(e)) from e


@public_router.get("/security/kev")
async def get_security_kev(response: Response, limit: int = Query(100, ge=1, le=500, description="Max KEV entries to return")):
    """Get actively-exploited CVEs (CISA KEV) plus matches against my stack.

    Reads ``data/security/security_latest.json`` (the Security tab's envelope)
    and returns the KEV items plus the ``stack_matches`` cross-reference
    (T-081): every KEV entry whose vendor/product hits one of the self-hosted
    stack services.
    """
    path = _get_data_dir() / SECURITY_FILE
    if not path.is_file():
        return _not_found(f"Security data file not found: {SECURITY_FILE}")
    try:
        envelope = _read_json_file(path)
        if not isinstance(envelope, dict):
            raise ValueError(f"Unexpected security payload type: {type(envelope).__name__}")
        items = envelope.get("items") or []
        stack_matches = envelope.get("stack_matches") or []
        response.headers["Cache-Control"] = "no-store"
        return {
            "generated_at": envelope.get("generated_at") or _file_mtime_iso(path),
            "kev_count": len(items),
            "items": items[:limit],
            "stack_matches": stack_matches,
        }
    except (OSError, json.JSONDecodeError, ValueError, TypeError, ValidationError) as e:
        logger.error(f"Error fetching security KEV: {e}")
        raise HTTPException(status_code=500, detail=str(e)) from e


_VALENCIA_TZ = ZoneInfo("Europe/Madrid")


def _fold(text: Any) -> str:
    """Lower-case and accent-free, so that ``musica`` names the category ``música``."""
    return "".join(ch for ch in unicodedata.normalize("NFD", str(text or "").strip().lower()) if not unicodedata.combining(ch))


def _valencia_moment(value: Any) -> datetime | None:
    """The moment a date of the file names, with its zone; None without a usable date.

    ``start_at`` (the files of T-143 and later) is an aware ISO moment and ``start_date`` a calendar
    date; a timestamp that carries no zone is València wall-clock time.
    """
    text = str(value or "").strip().split("[")[0].replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text) if text else None
    except ValueError:
        moment = None
    if moment is None:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=_VALENCIA_TZ)


def _valencia_day(event: dict[str, Any]) -> date | None:
    """The day an event starts, in València's time; None without a usable date."""
    for key in ("start_at", "start_date"):
        moment = _valencia_moment(event.get(key))
        if moment is not None:
            return moment.astimezone(_VALENCIA_TZ).date()
    return None


def _valencia_start(event: dict[str, Any]) -> float | None:
    """The instant an event starts, for the window of ``days``; None without a date.

    A date of the file is read as València's, as the window itself is (T-390): the same calendar date
    is the start of that day there. A date written in another way is read as every other date is.
    """
    moment = _valencia_moment(event.get("start_date"))
    if moment is not None:
        return moment.timestamp()
    return sortable_date(event.get("start_date")) or None


@public_router.get("/valencia/events")
async def get_valencia_events(
    response: Response,
    days: int = Query(0, ge=0, le=365, description="Only events starting within N days from now (0 = all); ignored when `from` or `to` is given"),
    # 1000, not 500: the file held 564 events on 2026-11-30 and there is no offset, so a lower cap made the rest unreachable (T-219).
    limit: int = Query(200, ge=1, le=1000, description="Max events to return; the file holds about 600"),
    category: Annotated[str | None, Query(description="Only this category, as the ETL names it (música, teatro, arte, tech, ferias, infantil, deporte, otro...); case and accents do not count")] = None,
    date_from: Annotated[date | None, Query(alias="from", description="First day of the window, YYYY-MM-DD; an event counts on its day in València's time")] = None,
    date_to: Annotated[date | None, Query(alias="to", description="Last day of the window, YYYY-MM-DD, inclusive")] = None,
):
    """Get Valencia events (for calendar automations).

    Reads ``data/valencia_events/valencia_events.json`` and returns the events
    as-is, permanent offers included (``is_permanent`` says which they are,
    T-219). With ``days > 0`` only events whose ``start_date`` falls from today
    (inclusive) up to N days from now are returned (events without a date are
    excluded from that filtered view only); today and the days are València's.
    ``from`` and ``to`` replace that
    window by a range of days (either end may be missing), and ``category``
    keeps one category; events without a date are excluded by any window.
    """
    path = _get_data_dir() / VALENCIA_EVENTS_FILE
    if not path.is_file():
        return _not_found(f"Valencia events file not found: {VALENCIA_EVENTS_FILE}")
    try:
        events = _read_json_file(path)
        if isinstance(events, dict):
            events = events.get("events") or events.get("items") or []
        if not isinstance(events, list):
            raise ValueError(f"Unexpected Valencia events payload type: {type(events).__name__}")
        wanted = _fold(category) if category else ""
        window = (date_from, date_to) if date_from or date_to else None
        if days > 0 or window or wanted:
            # The window opens at the start of today in València's time: an event dated today is still upcoming at 23:00 (T-160), and
            # «today» is the day there whatever the zone of the machine (T-390). A date-only start date is the midnight of that day.
            now = datetime.now(_VALENCIA_TZ)
            today_start = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            horizon = now.timestamp() + days * 86400
            kept = []
            for event in events:
                if not isinstance(event, dict):
                    continue
                if wanted and _fold(event.get("category") or "otro") != wanted:
                    continue
                if window:
                    day = _valencia_day(event)
                    if day is None or (date_from and day < date_from) or (date_to and day > date_to):
                        continue
                elif days > 0:
                    start = _valencia_start(event)
                    if start is None or not today_start <= start <= horizon:
                        continue
                kept.append(event)
            events = kept
        response.headers["Cache-Control"] = "no-store"
        return {
            "generated_at": _file_mtime_iso(path),
            "count": len(events),
            "items": events[:limit],
        }
    except (OSError, json.JSONDecodeError, ValueError, TypeError, ValidationError) as e:
        logger.error(f"Error fetching Valencia events: {e}")
        raise HTTPException(status_code=500, detail=str(e)) from e


@public_router.get("/spanish-aid/records")
async def get_spanish_aid_records(
    response: Response,
    territory: Annotated[AidTerritory | None, Query(description="Only this territory")] = None,
    kind: Annotated[AidKind | None, Query(description="Only calls (convocatoria) or only granted subsidies (concesion)")] = None,
    source: Annotated[str | None, Query(description="Only this portal file, by its key (espana_convocatorias, espana_concesiones, gva_oberta, gva_convocatorias, labora, valencia, godella, burjassot)")] = None,
    open_only: Annotated[bool, Query(description="Only the calls whose source says applications are open")] = False,
    q: Annotated[str | None, Query(description="Free text over the title, beneficiary, body, place and source; accents do not count and every word must appear")] = None,
    limit: int = Query(500, ge=1, le=5000, description="Max records to return"),
):
    """Get the calls and the granted subsidies the Spanish public portals publish (T-142, T-216).

    Reads the eight files under ``data/spanish_public_aid/output/`` — one per portal, from Burjassot to the
    state-wide BDNS — and returns the records as stored, each with ``source`` (the key of its portal file),
    newest first by the day the record entered its source (``published_date``: the concession of a grant, the
    registration of a call; a call the portal dates in no way by ``first_seen_date``), the undated ones last.
    ``/spanish-aid`` maps the same files onto the generic item
    shape and drops dates, amounts and beneficiaries; this one keeps them. ``attribution`` and ``legal_notice``
    repeat what the Base de Datos Nacional de Subvenciones asks for when its data is reused; they are present
    only when the answer holds a record of it.
    """
    if source and source not in {aid_source["key"] for aid_source in AID_SOURCES}:
        raise HTTPException(status_code=422, detail=f"Unknown source '{source}'. Known: {', '.join(aid_source['key'] for aid_source in AID_SOURCES)}")
    data_dir = _get_data_dir()
    found_any_file = False
    newest_mtime: str | None = None
    rows: list[tuple[float, dict[str, Any]]] = []
    words = _fold(q).split() if q else []
    for aid_source in AID_SOURCES:
        if source and aid_source["key"] != source:
            continue
        path = data_dir / AID_FILE_DIR / aid_source["file"]
        if not path.is_file():
            continue
        found_any_file = True
        try:
            raw = _read_json_file(path)
        except (OSError, json.JSONDecodeError, ValueError) as e:
            logger.warning(f"Skipping unreadable aid file {aid_source['file']}: {e}")
            continue
        mtime = _file_mtime_iso(path)
        if mtime and (newest_mtime is None or mtime > newest_mtime):
            newest_mtime = mtime
        for record in _coerce_item_list(raw):
            # The file of T-076 was a bare list of calls without kind or territory: they are those of its portal.
            if not isinstance(record, dict) or not record.get("title") or not (record.get("kind") or record.get("bdns_id") or record.get("amounts")):
                continue
            record = {**record, "kind": record.get("kind") or AidKind.CALL.value, "territory": record.get("territory") or aid_source["territory"]}
            if (territory and record["territory"] != territory.value) or (kind and record["kind"] != kind.value):
                continue
            if open_only and record.get("open_for_applications") is not True:
                continue
            item = {**record, "source": aid_source["key"]}
            if words:
                haystack = _fold(" ".join(str(item.get(field) or "") for field in AID_SEARCH_FIELDS))
                if not all(word in haystack for word in words):
                    continue
            # A record the portal dates in no way goes by the day it was first seen (T-307)
            rows.append((sortable_date(record.get("published_date") or record.get("first_seen_date")), item))
    if not found_any_file:
        return _not_found("No public aid data files found. Run the ETL pipelines first.")
    rows.sort(key=lambda row: row[0], reverse=True)
    items = [item for _, item in rows[:limit]]
    response.headers["Cache-Control"] = "no-store"
    body: dict[str, Any] = {"generated_at": newest_mtime, "count": len(items), "items": items}
    if any(item.get("bdns_id") for item in items):
        body["attribution"] = BDNS_ATTRIBUTION
        body["legal_notice"] = BDNS_LEGAL_NOTICE_URL
    return body
