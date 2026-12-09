"""Printables ETL — the most popular and the newest printable models of printables.com, one record per model.

What the source gives (checked on 2026-12-01 with ``requests``: no key, no
login, no browser, no cookie):

- The pages of ``www.printables.com`` sit behind Cloudflare: to a plain
  client, and to a headless browser that says what it is, they answer 403. The
  site's own front end reads its data from another host,
  ``api.printables.com/graphql/``, which answers an anonymous ``POST``: no
  challenge, no cookie, nothing but a user agent that names the tool.
- ``searchPrints2(query: "", printType: print, limit: 24, offset: 0,
  ordering:)`` with ``popular`` (the popularity ranking of the site: its
  all-time classics) or ``latest`` (the uploads of the last minutes). The
  endpoint is not documented; the name of the field, of its arguments and of
  its ordering values were read off the validation errors of the API, which
  answers them before it asks for anything else.
- Per model: id, slug, name, a plain-text summary, the counts the site
  publishes (likes, downloads, makes, remixes, collections), the publication
  date, an NSFW flag, the license, the tags and the author (handle and display
  name).

What it does not give:

- The URL of a model: the item type has no field for one. The page is built
  as the site writes it, ``/model/<id>-<slug>``.
- A reading of the ``?sort=popular`` page to compare with: that page is
  behind the challenge. ``popular`` is the ordering of the site's own search.
- Introspection (disabled on this endpoint).

A refused (403, 429, any other 4xx), unreadable or changed answer leaves the
last good file in place: the run logs a warning, and the freshness watcher
reports the file as stale after a day without a rewrite. When not one listing
can be read, the run fails instead of exiting 0: a dead source is not a quiet
day. Only a server error or a network error is retried. Adult content stays
out of the garden on the rule of ``common``.

Two requests per run, one per listing, with a pause between them. Feeds the
"Impresión 3D" subtab of Knowledge Garden (T-152).

Usage:
    uv run python -m src.etl.stl.printables_etl

Output:
    data/stl/printables_<listing>_latest.json (+ a timestamped snapshot)
"""

import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.stl import common
from src.exceptions.base import error_text
from src.models.stl import StlList
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("src.etl.stl.printables_etl")

PRINTABLES_BASE_URL = "https://www.printables.com"
PRINTABLES_API_URL = "https://api.printables.com/graphql/"

# The ordering of the API each listing is read with.
LIST_ORDERINGS: dict[StlList, str] = {"popular": "popular", "newest": "latest"}

# Listings fetched in production: one request per listing and per cycle.
FETCH_LISTINGS: tuple[StlList, ...] = common.STL_LISTS

# Models per request, the page size of the site. A run reads one page per listing.
PAGE_SIZE = 24

# What the endpoint needs to answer: a user agent that says what the tool is, and the content type of the POST.
HEADERS: dict[str, str] = {"User-Agent": SCRAPER_BRANDED_USER_AGENT, "Accept": "application/json", "Content-Type": "application/json"}

SEARCH_QUERY = """query StlListing($limit: Int, $offset: Int, $ordering: SearchChoicesEnum!) {
  searchPrints2(query: "", printType: print, limit: $limit, offset: $offset, ordering: $ordering) {
    items {
      id name slug summary
      likesCount downloadCount makesCount remixCount collectionsCount
      datePublished nsfw
      license { name }
      tags { name }
      user { handle publicUsername }
    }
  }
}
"""


def _usable_id(value: Any) -> bool:
    """A positive integer or a non-empty string: what identifies a model at the site."""
    if isinstance(value, bool):
        return False
    return value > 0 if isinstance(value, int) else isinstance(value, str) and value.strip() != ""


def parse_printables_listing(payload: Any) -> list[dict[str, Any]]:
    """The models of one listing's answer, in the site's order, as the API gives them.

    A model without a usable id or name is left out and counted; a model the
    answer repeats is kept once, at its first position.
    """
    block = ((payload.get("data") or {}).get("searchPrints2") if isinstance(payload, dict) else None) or {}
    items = block.get("items") if isinstance(block, dict) else None
    models: dict[str, dict[str, Any]] = {}
    dropped = 0
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not _usable_id(item.get("id")) or not common.as_text(item.get("name")):
            dropped += 1
            continue
        models.setdefault(str(item["id"]), item)
    if dropped:
        logger.warning(f"{dropped} Printables models without a usable id or name were left out")
    logger.info(f"Parsed {len(models)} Printables models")
    return list(models.values())


def normalize_printables(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The API's models in the shape ``common`` stores, each with its rank: its position on the listing."""
    normalized: list[dict[str, Any]] = []
    for rank, item in enumerate(items, 1):
        user = item.get("user")
        license_ = item.get("license")
        tags = item.get("tags")
        handle = common.as_text(user.get("handle")) if isinstance(user, dict) else ""
        model_id = common.as_text(item.get("id")) or str(item.get("id"))
        slug = common.as_text(item.get("slug"))
        normalized.append(
            {
                "rank": rank,
                "title": common.as_text(item.get("name")),
                "url": f"{PRINTABLES_BASE_URL}/model/{model_id}-{slug}" if slug else f"{PRINTABLES_BASE_URL}/model/{model_id}",
                "summary": common.plain_summary(item.get("summary")),
                "author": (common.as_text(user.get("publicUsername")) if isinstance(user, dict) else "") or handle,
                "author_handle": handle,
                "likes_count": common.as_int(item.get("likesCount")),
                "downloads_count": common.as_int(item.get("downloadCount")),
                "makes_count": common.as_int(item.get("makesCount")),
                "remixes_count": common.as_int(item.get("remixCount")),
                "collections_count": common.as_int(item.get("collectionsCount")),
                "license": common.as_text(license_.get("name")) if isinstance(license_, dict) else "",
                "tags": common.as_strings(tag.get("name") for tag in tags if isinstance(tag, dict)) if isinstance(tags, list) else [],
                "model_published_at": common.as_datetime(item.get("datePublished")),
                "model_id": model_id,
                "nsfw": item["nsfw"] if isinstance(item.get("nsfw"), bool) else None,
            }
        )
    return normalized


def build_records(items: list[dict[str, Any]], listing: StlList, *, snapshot_at: datetime, first_seen: dict[str, datetime] | None = None) -> list[dict[str, Any]]:
    """Turn the API's models of one listing into stored records, in the site's order."""
    return common.build_records(normalize_printables(items), "printables", listing, snapshot_at=snapshot_at, first_seen=first_seen)


@with_retry
def _post(url: str, payload: dict[str, Any]) -> requests.Response:
    """One POST. Network and server errors are retried with a backoff; a refused request is returned as it is."""
    response = requests.post(url, json=payload, headers=HEADERS, timeout=common.REQUEST_TIMEOUT_SECONDS)
    if response.status_code >= 500:
        response.raise_for_status()
    return response


def fetch_printables_listing(listing: StlList) -> list[dict[str, Any]] | None:
    """The normalized models of one listing, or ``None`` when the source gave nothing usable.

    A refused or unreadable answer is logged and left to the caller, who keeps
    the last good file.
    """
    ordering = LIST_ORDERINGS[listing]
    label = common.LISTING_LABELS[listing]
    logger.info(f"Fetching the Printables {label} listing (ordering {ordering}) from {PRINTABLES_API_URL}")
    payload = {"operationName": "StlListing", "variables": {"limit": PAGE_SIZE, "offset": 0, "ordering": ordering}, "query": SEARCH_QUERY}
    try:
        response = _post(PRINTABLES_API_URL, payload)
    except requests.RequestException as exc:
        logger.warning(f"Could not fetch the Printables {label} listing ({error_text(exc)})")  # the class and the status: the message of a failed request repeats the address (T-410)
        return None
    reason = common.blocked_reason(response)
    if reason:
        logger.warning(f"Printables did not answer the {label} listing ({reason}); not retrying this run")
        return None
    try:
        answer = response.json()
    except ValueError:
        logger.warning(f"Printables answered the {label} listing with something that is not JSON; not retrying this run")
        return None
    errors = answer.get("errors") if isinstance(answer, dict) else None
    if errors:
        first = errors[0].get("message") if isinstance(errors[0], dict) else errors[0]
        logger.warning(f"Printables answered the {label} listing with a GraphQL error: {first}")
        return None
    models = normalize_printables(parse_printables_listing(answer))
    if not models:
        logger.warning(f"The Printables {label} listing carries no model: the API changed or is blocked")
    return models or None


def latest_path(output_dir: str | Path, listing: StlList) -> Path:
    """The file the dashboard reads for one listing."""
    return common.latest_path(output_dir, "printables", listing)


def run(now: datetime | None = None, listings: tuple[StlList, ...] = FETCH_LISTINGS, output_dir: str | Path | None = None) -> dict[str, int]:
    """Fetch every listing and save it.

    Args:
        now: Time of the snapshot, for the records' dates; now (UTC) by default.
        listings: The listings to fetch.
        output_dir: Where to write; the project's ``data/stl/`` by default.

    Returns:
        Models written per listing. A 0 means the source gave nothing usable,
        or nothing that is not adult content, and the previous file was left
        in place.

    Raises:
        RuntimeError: When not one listing gave a model. Nothing was saved,
        and the previous files are left in place.
        ETLError: When a previous file cannot be read whole (``load_first_seen``).
        No listing was asked and nothing was saved.
    """
    folder = Path(output_dir) if output_dir is not None else common.data_folder()
    snapshot_at = now or datetime.now(UTC)
    # Every previous file is read before the first one is rewritten: a model that leaves one listing for the other in
    # this run keeps the sighting of the file that is about to go.
    stamps = common.load_first_seen([latest_path(folder, name) for name in listings])
    written: dict[str, int] = {}
    # The listings the source answered, before the adult blocklist: a run without one read nothing.
    read: list[StlList] = []
    for index, listing in enumerate(listings):
        if index:
            time.sleep(common.REQUEST_DELAY_SECONDS)
        models = fetch_printables_listing(listing)
        if not models:
            logger.warning(f"No usable {common.LISTING_LABELS[listing]} listing from Printables: {latest_path(folder, listing).name} is left as it was")
            written[listing] = 0
            continue
        read.append(listing)
        written[listing] = common.store_list(models, "printables", listing, snapshot_at=snapshot_at, stamps=stamps, folder=folder)
    if not read:
        asked = ", ".join(common.LISTING_LABELS[name] for name in listings)
        raise RuntimeError(f"Printables ETL read nothing: none of the {len(listings)} listings asked ({asked}) gave a model; nothing was saved and the previous file is kept")
    return written


def main() -> None:
    """Run the Printables ETL."""
    logger.info("Starting Printables ETL")
    try:
        run()
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        logger.error(f"Printables ETL failed: {error_text(exc)}")  # the class and the status, never the message of a request error: it repeats the address (T-410); a local error keeps its message
        raise


if __name__ == "__main__":
    main()
