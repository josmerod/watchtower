"""Epic Games Store free games, read through the open JSON API of Free To Keep.

Epic's own storefront is closed to a client without a browser. Measured on 2026-12-01: the GraphQL proxy the
free-games page calls (``www.epicgames.com/store/backend/graphql-proxy``, which redirects to
``store.epicgames.com/backend/graphql-proxy``) and the page itself answered a Cloudflare managed challenge
(``Cf-Mitigated: challenge``, HTTP 403) to a plain client with a browser's user agent and headers as well as to
one naming this tool; the catalog endpoint ``graphql.epicgames.com/graphql`` answered 404 "Gone"; and the REST
host of the first version, ``store-site.ak.epicgames.com``, no longer resolves.

So the offers come from Free To Keep (https://freetokeep.gg/feeds), a community site that aggregates the
free-to-keep offers of several stores into a public JSON API: no key, no cookies, 60 requests a minute and
answers cached for five minutes. Its own account of the data: "Offers are aggregated from public feeds and
store pages, and they can be wrong, late or withdrawn." What the route gives, and what it does not:

- the offers live right now on the PC store (``store=epic-pc``): when each one started, when it ends, its tags
  and an image on Epic's CDN. The offers of the mobile apps (``store=epic``) are left out: they are another
  programme, and they list one title twice.
- no upcoming offer: the mirror lists what is live.
- no Epic product address: ``url`` is the mirror's page, which carries the claim button. None is built from a
  title, because a guessed address is a link to a 404 for every game whose slug differs from its title.

One request a run. A refusal (any 4xx) is not asked again; a server error or a lost connection is, three
attempts in all. A failed run exits 1 and leaves the previous file as it was. An answer with no live offer is
a good run that writes an empty list: a game whose offer ended is not shown as free for two more hours. The
credit the mirror asks for is the ``source`` of every record.

Usage:
    uv run python src/etl/goldigging/epic_free_games_etl.py

Output:
    - data/epic_free_games/output/epic_free_games_latest.json (the Shopping + Scavenging tab reads it)
"""

import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.exceptions.base import error_frames, error_text
from src.utils.file_system import get_project_root
from src.utils.logging import get_logger
from src.utils.text import html_to_text

logger = get_logger("src.etl.goldigging.epic_free_games_etl")

API_URL = "https://freetokeep.gg/api/v1/offers"
PARAMS: dict[str, str | int] = {"store": "epic-pc", "limit": 50}  # the PC store alone; the limit is what one page of the mirror holds
HEADERS = {"User-Agent": SCRAPER_BRANDED_USER_AGENT, "Accept": "application/json"}
REQUEST_TIMEOUT = 30
ATTEMPTS = 3
RETRY_PAUSE_SECONDS = (2, 4)  # before the second and the third attempt
OUTPUT_FILE = Path("data/epic_free_games/output/epic_free_games_latest.json")

# The tags the mirror puts on every Epic offer. They say nothing about the game.
GENERIC_TAGS = frozenset({"Epic Games", "PC", "Game"})


class EpicSourceError(Exception):
    """The mirror could not be read: the run gives up and the previous file stays.

    Its message says what the mirror did (a status, the class of a failure, what was wrong with the answer) and never the
    address that was asked for: a log line repeats the message, and an address can carry a key (T-410).
    """


def _utc_iso(value: Any) -> str:
    """A date of the mirror ("2026-11-26T16:00:00.000Z") as ISO 8601 in UTC, the same on every machine; "" without one."""
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat()


def _shown(iso: str) -> str:
    """An ISO date as the «Fecha» column of the tab shows one."""
    return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M UTC")


def build_record(item: dict[str, Any], now_iso: str) -> dict[str, Any] | None:
    """One offer in the display shape of the tab; None without a title or without the date it ends.

    ``published`` is when the offer became free, or "" when the mirror gives no start: never ``now_iso``, the clock of the run. That
    clock is ``fetched_at``, where every reader that needs a date finds it; the freshness watcher takes none (T-390).
    """
    title = html_to_text(item.get("title") if isinstance(item.get("title"), str) else None)
    ends_at = _utc_iso(item.get("endsAt"))
    if not title or not ends_at:
        return None
    published = _utc_iso(item.get("startsAt")) or _utc_iso(item.get("publishedAt"))

    parts = [f"Epic Games Store: gratis hasta {_shown(ends_at)}"]
    original_price = item.get("originalPrice")
    if original_price:
        parts.append(f"Precio habitual: {html_to_text(str(original_price))}")
    tags = [tag for tag in (html_to_text(entry) for entry in item.get("tags") or [] if isinstance(entry, str)) if tag and tag not in GENERIC_TAGS]
    if tags:
        parts.append("Etiquetas: " + ", ".join(tags))

    return {
        "title": title,
        "link": str(item.get("url") or ""),
        "published": published,
        "summary": " · ".join(parts),
        "category": "epic_free",
        "source": "Epic Games Store (vía Free To Keep)",
        "price": "Gratis",
        "deal_type": "Juego",
        "expires_at": ends_at,
        "status": "active",
        "offer_id": str(item.get("id") or ""),
        "original_price": original_price,
        "image": str(item.get("imageUrl") or ""),
        "fetched_at": now_iso,
    }


def build_records(payload: dict[str, Any], now_iso: str | None = None) -> list[dict[str, Any]]:
    """The records of an answer, the offer that ends first on top; an answer with no live offer gives an empty list."""
    stamp = now_iso or datetime.now(UTC).isoformat(timespec="seconds")
    items = payload.get("items") if isinstance(payload, dict) else None
    records = [record for item in items or [] if isinstance(item, dict) for record in (build_record(item, stamp),) if record]
    records.sort(key=lambda record: (record["expires_at"], record["title"]))
    return records


def _read_payload(response: requests.Response) -> dict[str, Any]:
    """The JSON of an answer, checked for the one thing the mirror promises: a list under ``items``."""
    try:
        payload = response.json()
    except ValueError:
        # ``from None``: the decoder's error is left beneath this one neither in a log line nor in a traceback (T-410)
        raise EpicSourceError("the answer is not JSON") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise EpicSourceError("the answer holds no list of items")
    return payload


def fetch_payload() -> dict[str, Any]:
    """Ask the mirror; a server error or a lost connection is asked again, a refusal is final.

    EpicSourceError when the mirror refused, did not answer or answered something else. Its message names the status or
    the class of the failure, and nothing else: neither the address that was asked for, nor a word of a response body.
    """
    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = requests.get(API_URL, params=PARAMS, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            reason = f"no answer ({type(exc).__name__})"
            final = False
        else:
            if response.status_code == 200:
                return _read_payload(response)
            reason = f"HTTP {response.status_code}"
            final = 400 <= response.status_code < 500
        if final:
            raise EpicSourceError(reason)
        if attempt < ATTEMPTS:
            logger.warning(f"Epic free games: {reason}; asking again")
            time.sleep(RETRY_PAUSE_SECONDS[attempt - 1])
    raise EpicSourceError(f"{reason}, {ATTEMPTS} attempts")


def fetch_free_games() -> list[dict[str, Any]]:
    """The Epic offers live right now, the one that ends first on top; EpicSourceError when the mirror could not be read."""
    return build_records(fetch_payload())


def _save(records: list[dict[str, Any]], output_path: Path) -> None:
    """Write the file in one step, so that a failed write leaves the previous file whole for the dashboard."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    partial_path = output_path.with_name(output_path.name + ".partial")
    try:
        partial_path.write_text(json.dumps(records, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(partial_path, output_path)
    except OSError:
        partial_path.unlink(missing_ok=True)
        raise


def main() -> None:
    """Read the offers once; the exit code tells the scheduler whether the file is fresh."""
    logger.info("Starting Epic Free Games ETL")
    try:
        records = fetch_free_games()
    except EpicSourceError as e:
        # A source that refused or did not answer: a failed run, not a quiet one
        # What error_text gives: the class, and the message, which is built without the address that was asked for (T-410)
        logger.error(f"Epic Free Games ETL failed: {error_text(e)}")
        sys.exit(1)
    except Exception as e:  # broad by design: whole-pipeline wrapper (fetch + parse)
        # The run ends here without raising the error again: its frames stay (T-410), with the class of the error and what
        # error_text keeps of its message
        logger.error(f"Epic Free Games ETL failed: {error_text(e)}\n{error_frames(e)}")
        sys.exit(1)
    if not records:
        logger.warning("No Epic offer is live right now: an empty list is written, so none that ended is shown as free")
    output_path = Path(get_project_root()) / OUTPUT_FILE
    try:
        _save(records, output_path)
    except OSError as e:
        logger.error(f"Epic Free Games ETL failed: cannot write {output_path} ({type(e).__name__})")
        sys.exit(1)
    logger.info(f"Saved {len(records)} Epic offers to {output_path}")


if __name__ == "__main__":
    main()
