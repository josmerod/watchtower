"""MakerWorld ETL — the most popular and the newest printable models of makerworld.com, one record per model.

What the source gives (checked on 2026-12-01, with no key, no account and no cookie):

- The listing pages sit behind Cloudflare. To a plain client ``/en/3d-models``
  answers 403 (a challenge), and so does the Next.js data route of the page.
  To a headless Chromium that says what it is — the user agent that names the
  tool, no stealth — the page answers 200: the site renders the listing on the
  server, and its HTML carries it as the ``__NEXT_DATA__`` document
  (``props.pageProps.designs``, 20 designs with their counts, their author
  and their upload date). That is the only keyless route found to the lists,
  so this ETL is the browser-based kind; the production image ships Chromium.
- ``?orderBy=`` picks the listing: ``hotScore`` (Trending, the ranking the
  site opens on, taken here as the popular list), ``boosts``, ``newUploads``
  (Newest), ``downloadCount``, ``likeCount`` and ``random``. The popularity
  orderings rank the models of a time window, not the all-time classics.
- The listing carries no summary. The detail of a design does:
  ``GET /api/v1/design-service/design/<id>``, which answers a plain client
  with JSON. The ETL asks it for each design of the two pages, once per run.

What it does not give:

- A plain-client route to the lists. ``POST /api/v1/search-service/design/search``
  answers 403 ``CSRF error: missing_cookie``: it needs a cookie, so it is out.
  The page calls no listing API: the list is in the document.
- Remixes, which the site does not count, or the summary on the listing page.

A refused page (403, 429, Cloudflare's interstitial or block page), a
navigation that fails or a document that is not the listing asked for leaves
the last good file in place: the run logs a warning, and the freshness
watcher reports the file as stale after a day without a rewrite. When not one
listing can be read, the run fails instead of exiting 0: a dead source is not
a quiet day. The detail pass is best effort: at its first refusal or network
error it stops asking, the models not asked are stored without a summary, and
the listings are stored all the same. Adult content stays out of the garden on
the rule of ``common``.

One run loads two pages and asks up to forty details, a second apart (about
a minute). Feeds the "Impresión 3D" subtab of Knowledge Garden (T-152).

Usage:
    uv run python -m src.etl.stl.makerworld_etl

Output:
    data/stl/makerworld_<listing>_latest.json (+ a timestamped snapshot)
"""

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, sync_playwright

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.stl import common
from src.exceptions.base import error_text
from src.models.stl import StlList
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("src.etl.stl.makerworld_etl")

MAKERWORLD_BASE_URL = "https://makerworld.com"
LISTING_PATH = "/en/3d-models"
DETAIL_PATH = "/api/v1/design-service/design/{design_id}?handle=en"

# The ``orderBy`` of the listing page each listing is read with.
LIST_ORDERINGS: dict[StlList, str] = {"popular": "hotScore", "newest": "newUploads"}

# Listings fetched in production: one page load per listing and per cycle.
FETCH_LISTINGS: tuple[StlList, ...] = common.STL_LISTS

PAGE_TIMEOUT_MS = 45_000
BROWSER_LOCALE = "en-US"
# The document Next.js renders the page's data into.
NEXT_DATA_SCRIPT = "() => { const el = document.getElementById('__NEXT_DATA__'); return el ? el.textContent : null; }"
# What the detail endpoint needs to answer: a user agent that says what the tool is.
DETAIL_HEADERS: dict[str, str] = {"User-Agent": SCRAPER_BRANDED_USER_AGENT, "Accept": "application/json"}


class DetailRefused(Exception):
    """The detail endpoint answered a refusal (a 4xx, a 429, a Cloudflare challenge): the pass stops asking."""


class _Pacer:
    """The pause between two requests of a run: nothing before the first, ``REQUEST_DELAY_SECONDS`` before each next."""

    def __init__(self) -> None:
        self._requests = 0

    def pause(self) -> None:
        if self._requests:
            time.sleep(common.REQUEST_DELAY_SECONDS)
        self._requests += 1


def _usable_id(value: Any) -> bool:
    """A positive integer or a non-empty string: what identifies a design at the site."""
    if isinstance(value, bool):
        return False
    return value > 0 if isinstance(value, int) else isinstance(value, str) and value.strip() != ""


def parse_makerworld_listing(payload: Any, ordering: str) -> list[dict[str, Any]] | None:
    """The designs of one listing page's ``__NEXT_DATA__``, in the site's order, as the page gives them.

    ``None`` when the document is not that listing: no list of designs, or a
    page the site served in another ordering than the one asked for. A design
    without a usable id or title is left out and counted; a design the page
    repeats is kept once, at its first position.
    """
    if not isinstance(payload, dict):
        return None
    query = payload.get("query")
    served = query.get("orderBy") if isinstance(query, dict) else None
    if served is not None and served != ordering:
        logger.warning(f"MakerWorld served its listing ordered by {served!r}, not by {ordering!r}: the page changed or redirected")
        return None
    props = payload.get("props")
    page_props = props.get("pageProps") if isinstance(props, dict) else None
    designs = page_props.get("designs") if isinstance(page_props, dict) else None
    if not isinstance(designs, list) or not designs:
        return None
    kept: dict[str, dict[str, Any]] = {}
    dropped = 0
    for design in designs:
        if not isinstance(design, dict) or not _usable_id(design.get("id")) or not common.as_text(design.get("title")):
            dropped += 1
            continue
        kept.setdefault(str(design["id"]), design)
    if dropped:
        logger.warning(f"{dropped} MakerWorld designs without a usable id or title were left out")
    logger.info(f"Parsed {len(kept)} MakerWorld designs of the {ordering} listing")
    return list(kept.values()) or None


def _tags(values: Any) -> list[str]:
    """The tags of a design without the repeats the page carries under another case ("SKADIS", "Skadis")."""
    tags: list[str] = []
    seen: set[str] = set()
    for value in values if isinstance(values, list) else []:
        text = common.as_text(value)
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            tags.append(text)
    return tags


def normalize_designs(designs: list[dict[str, Any]], summaries: dict[str, str]) -> list[dict[str, Any]]:
    """The page's designs in the shape ``common`` stores: each with its rank (its position on the listing) and the summary its detail gave.

    Args:
        designs: Designs as ``parse_makerworld_listing`` returns them.
        summaries: ``design id -> summary`` as ``fetch_summaries`` returns it;
            a design missing from it has no summary.
    """
    normalized: list[dict[str, Any]] = []
    for rank, design in enumerate(designs, 1):
        creator = design.get("designCreator")
        name = common.as_text(creator.get("name")) if isinstance(creator, dict) else ""
        model_id = common.as_text(design.get("id")) or str(design.get("id"))
        slug = common.as_text(design.get("slug"))
        normalized.append(
            {
                "rank": rank,
                "title": common.as_text(design.get("title")),
                "url": f"{MAKERWORLD_BASE_URL}/en/models/{model_id}-{slug}" if slug else f"{MAKERWORLD_BASE_URL}/en/models/{model_id}",
                "summary": summaries.get(model_id, ""),
                "author": name,
                "author_handle": common.as_text(creator.get("handle")) if isinstance(creator, dict) else "",
                "likes_count": common.as_int(design.get("likeCount")),
                "downloads_count": common.as_int(design.get("downloadCount")),
                "makes_count": common.as_int(design.get("printCount")),
                "collections_count": common.as_int(design.get("collectionCount")),
                "license": common.as_text(design.get("license")),
                "tags": _tags(design.get("tags")),
                "model_published_at": common.as_datetime(design.get("createTime")),
                "model_id": model_id,
                "nsfw": design["nsfw"] if isinstance(design.get("nsfw"), bool) else None,
            }
        )
    return normalized


def build_records(designs: list[dict[str, Any]], listing: StlList, *, snapshot_at: datetime, first_seen: dict[str, datetime] | None = None, summaries: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Turn the page's designs of one listing into stored records, in the site's order."""
    return common.build_records(normalize_designs(designs, summaries or {}), "makerworld", listing, snapshot_at=snapshot_at, first_seen=first_seen)


def detail_summary(payload: Any) -> str:
    """The summary in a design's detail, as plain text; empty without one."""
    return common.plain_summary(payload.get("summary")) if isinstance(payload, dict) else ""


@with_retry
def _get(url: str) -> requests.Response:
    """One GET. Network and server errors are retried with a backoff; a refused request is returned as it is."""
    response = requests.get(url, headers=DETAIL_HEADERS, timeout=common.REQUEST_TIMEOUT_SECONDS)
    if response.status_code >= 500:
        response.raise_for_status()
    return response


def fetch_design_summary(design_id: int | str) -> str:
    """The summary of one design from its detail; empty when the detail carries none.

    Raises:
        DetailRefused: The endpoint answered a refusal: the pass stops asking.
        requests.RequestException: A network or server error that outlasted the retries.
    """
    response = _get(f"{MAKERWORLD_BASE_URL}{DETAIL_PATH.format(design_id=design_id)}")
    reason = common.blocked_reason(response)
    if reason:
        raise DetailRefused(reason)
    try:
        payload = response.json()
    except ValueError:
        logger.warning(f"MakerWorld answered the detail of design {design_id} with something that is not JSON")
        return ""
    return detail_summary(payload)


def fetch_summaries(listings: dict[str, list[dict[str, Any]] | None], pacer: _Pacer | None = None) -> dict[str, str]:
    """Ask the detail of every design of the listings, each once: ``design id -> summary``.

    A design that was not asked, or whose detail carries none, maps to an
    empty summary. Best effort: at the first refusal or network error the pass
    stops asking, and the models not asked keep no summary.
    """
    pacer = pacer if pacer is not None else _Pacer()
    summaries: dict[str, str] = {}
    for designs in listings.values():
        for design in designs or []:
            summaries.setdefault(str(design["id"]), "")
    for asked, model_id in enumerate(summaries):
        pacer.pause()
        try:
            summaries[model_id] = fetch_design_summary(model_id)
        except (DetailRefused, requests.RequestException) as exc:
            # The design by its id and the class of the error: the message of a failed request repeats the address of the detail (T-410)
            not_asked = len(summaries) - asked - 1
            logger.warning(f"MakerWorld did not answer the detail of design {model_id} ({error_text(exc)}); the rest of the pass is skipped and {not_asked} models are stored without a summary")
            break
    return summaries


def read_listing_page(page: Page, ordering: str) -> list[dict[str, Any]] | None:
    """Open one listing page in a browser page and read its designs; ``None`` when the site refused or served something else."""
    url = f"{MAKERWORLD_BASE_URL}{LISTING_PATH}?orderBy={ordering}"
    logger.info(f"Opening the MakerWorld {ordering} listing at {url}")
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
        status = response.status if response is not None else None
        title = page.title()
        if status is None or status >= 400 or common.refused_title(title):
            logger.warning(f"MakerWorld did not serve the {ordering} listing (HTTP {status}, {title!r}); not retrying this run")
            return None
        document = page.evaluate(NEXT_DATA_SCRIPT)
    except PlaywrightError as exc:
        # The class of the browser's error: its message names the page it was navigating to (T-410)
        logger.warning(f"Could not read the MakerWorld {ordering} listing ({error_text(exc)}); not retrying this run")
        return None
    try:
        payload = json.loads(document) if isinstance(document, str) else None
    except ValueError:
        payload = None
    designs = parse_makerworld_listing(payload, ordering)
    if designs is None:
        logger.warning(f"The MakerWorld {ordering} listing page carries no list of designs: the page changed or is blocked")
    return designs


def fetch_makerworld_listings(listings: tuple[StlList, ...] = FETCH_LISTINGS, pacer: _Pacer | None = None) -> dict[str, list[dict[str, Any]] | None]:
    """Read every listing page in one headless browser, a fresh context per page: ``listing -> designs``, ``None`` for one the site did not serve.

    The browser is an honest one: headless Chromium under the user agent that
    names the tool, no stealth, no cookie carried from a page to the next.
    A page that fails to close, or a browser that fails to, is still closed.

    Args:
        listings: The listings to read.
        pacer: The run's pauses; a fresh one when the function stands alone.
    """
    pacer = pacer if pacer is not None else _Pacer()
    fetched: dict[str, list[dict[str, Any]] | None] = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            for listing in listings:
                pacer.pause()
                context = browser.new_context(user_agent=SCRAPER_BRANDED_USER_AGENT, locale=BROWSER_LOCALE)
                try:
                    fetched[listing] = read_listing_page(context.new_page(), LIST_ORDERINGS[listing])
                finally:
                    context.close()
        finally:
            browser.close()
    return fetched


def latest_path(output_dir: str | Path, listing: StlList) -> Path:
    """The file the dashboard reads for one listing."""
    return common.latest_path(output_dir, "makerworld", listing)


def run(now: datetime | None = None, listings: tuple[StlList, ...] = FETCH_LISTINGS, output_dir: str | Path | None = None) -> dict[str, int]:
    """Read every listing, then its details, and save the listings.

    Args:
        now: Time of the snapshot, for the records' dates; now (UTC) by default.
        listings: The listings to read.
        output_dir: Where to write; the project's ``data/stl/`` by default.

    Returns:
        Models written per listing. A 0 means the source gave nothing usable,
        or nothing that is not adult content, and the previous file was left
        in place.

    Raises:
        RuntimeError: When not one listing gave a design. Nothing was saved,
        and the previous files are left in place.
        ETLError: When a previous file cannot be read whole (``load_first_seen``).
        No page was opened and nothing was saved.
    """
    folder = Path(output_dir) if output_dir is not None else common.data_folder()
    snapshot_at = now or datetime.now(UTC)
    # Every previous file is read before the first one is rewritten: a model that leaves one listing for the other in
    # this run keeps the sighting of the file that is about to go.
    stamps = common.load_first_seen([latest_path(folder, name) for name in listings])
    pacer = _Pacer()
    fetched = fetch_makerworld_listings(listings, pacer)
    summaries = fetch_summaries(fetched, pacer)
    written: dict[str, int] = {}
    # The listings the site served, before the adult blocklist: a run without one read nothing.
    read: list[StlList] = []
    for listing in listings:
        designs = fetched.get(listing)
        if not designs:
            logger.warning(f"No usable {common.LISTING_LABELS[listing]} listing from MakerWorld: {latest_path(folder, listing).name} is left as it was")
            written[listing] = 0
            continue
        read.append(listing)
        written[listing] = common.store_list(normalize_designs(designs, summaries), "makerworld", listing, snapshot_at=snapshot_at, stamps=stamps, folder=folder)
    if not read:
        asked = ", ".join(common.LISTING_LABELS[name] for name in listings)
        raise RuntimeError(f"MakerWorld ETL read nothing: none of the {len(listings)} listings asked ({asked}) gave a design; nothing was saved and the previous file is kept")
    return written


def main() -> None:
    """Run the MakerWorld ETL."""
    logger.info("Starting MakerWorld ETL")
    try:
        run()
    except Exception as exc:  # broad by design: whole-pipeline wrapper (browser + network fetch + parse + save)
        logger.error(f"MakerWorld ETL failed: {error_text(exc)}")  # the class and the status, never the message of a request error: it repeats the address (T-410); a local error keeps its message
        raise


if __name__ == "__main__":
    main()
