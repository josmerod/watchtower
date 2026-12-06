"""Smithery ETL — the MCP servers of the Smithery registry, one record per server, by use count.

What the source gives (checked on 2026-12-01 with ``requests``: no key, no login, no browser):

- ``https://registry.smithery.ai/servers?page=1&pageSize=100`` answers JSON: ``servers``, up to 100 objects, and
  ``pagination``. The registry allows crawling (``robots.txt``: ``Allow: /``) and caches the answer for four hours.
- Per server: its qualified name, display name, description, use count, whether it is verified and whether Smithery
  itself maintains it, a homepage, when it entered the registry, and its icon.

What it does not give: the ranking the tab wants. The registry answers its own order (verified servers first, then
the rest by an internal popularity), so the ETL re-sorts the rows it answered by ``useCount``, which is the figure
the tab shows, and keeps the registry's position in ``registry_rank``. The 100 rows answered are the registry's
first page, not necessarily the 100 most used.

The link of a record is the homepage the registry gives (80 of the first 100 on 2026-12-01). The server pages of
smithery.ai are not a reliable target: they exist for a few servers only (``/servers/exa`` answered, the rest
404). A server without an external homepage links to its document in the registry,
``https://registry.smithery.ai/servers/<qualifiedName>``, which always answers.

A refused, empty or changed answer leaves the last good file in place (see ``common``), and a run that reads nothing
fails instead of exiting 0. Feeds the "Smithery" subtab of Skills & MCPs (T-141). One request per run.

Usage:
    uv run python -m src.etl.skills_mcp.smithery_etl

Output:
    data/skills_mcp/smithery_servers_latest.json (+ a timestamped snapshot)
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.etl.skills_mcp.common import Ranking, datetime_or_none, fail_if_nothing_read, first_seen_key, int_or_none, report, run_rankings
from src.etl.skills_mcp.common import text as _text
from src.exceptions.base import error_text
from src.models.skills_mcp import SmitheryServerModel
from src.utils.logging import get_logger

logger = get_logger("src.etl.skills_mcp.smithery_etl")

SOURCE = "Smithery"
REGISTRY_URL = "https://registry.smithery.ai/servers?page=1&pageSize=100"
ACCEPT = "application/json"
# The registry's document of one server, the link of a record without an external homepage.
REGISTRY_BASE_URL = "https://registry.smithery.ai"
# What the registry names as the homepage of the servers it maintains: a page of its own site, not an external one.
_OWN_SITE = ("https://smithery.ai/", "https://www.smithery.ai/")


def parse_registry(document: str) -> list[dict[str, Any]]:
    """The servers of one registry answer, best used first, each carrying the registry's own position in ``registryRank``.

    A server without a usable ``qualifiedName`` is left out and counted; one listed twice is kept once. A use
    count that is not a number ranks last, in the registry's order. Anything that is not a list of servers
    gives an empty list; a document that is not JSON raises ``ValueError``, which the run loop takes as no ranking.
    """
    data = json.loads(document)
    servers = data.get("servers") if isinstance(data, dict) else None
    entries: dict[str, dict[str, Any]] = {}
    dropped = 0
    for position, server in enumerate(servers if isinstance(servers, list) else [], start=1):
        name = _text(server.get("qualifiedName")) if isinstance(server, dict) else ""
        if not name:
            dropped += 1
            continue
        if name in entries:
            continue
        entries[name] = {**server, "registryRank": position}
    if dropped:
        logger.warning(f"{dropped} smithery servers without a usable name were left out")
    # Best used first. ``sorted`` is stable, so servers with the same count (or none) keep the registry's order.
    return sorted(entries.values(), key=lambda entry: -_use_count(entry))


def _use_count(entry: dict[str, Any]) -> int:
    """The use count of one server, for the sort; a count that is not a number ranks last."""
    count = int_or_none(entry.get("useCount"))
    return count if count is not None else -1


def build_records(entries: list[dict[str, Any]], *, snapshot_at: datetime, first_seen: dict[str, datetime] | None = None) -> list[dict[str, Any]]:
    """Turn the registry's servers into one stored record per server, best used first.

    Args:
        entries: Servers as ``parse_registry`` returns them.
        snapshot_at: When the answer was read; a naive value is taken as UTC.
        first_seen: ``first_seen_key(url, title) -> first_seen`` of the previous file. A server missing from it is detected at ``snapshot_at``.

    Returns:
        The records as the model serializes them. What the source leaves out stays empty. The link is the
        server's homepage when the registry gives an external one, and its document in the registry otherwise.
    """
    snapshot_at = (snapshot_at if snapshot_at.tzinfo else snapshot_at.replace(tzinfo=UTC)).replace(microsecond=0)
    stamps = first_seen or {}
    records: list[dict[str, Any]] = []
    for position, server in enumerate(entries, start=1):
        name = _text(server.get("qualifiedName"))
        slug = _text(server.get("slug"))
        title = _text(server.get("displayName")) or name
        # The registry names its own page as the homepage of the servers it maintains: not an external site.
        homepage = _text(server.get("homepage"))
        if homepage.startswith(_OWN_SITE):
            homepage = ""
        url = homepage or f"{REGISTRY_BASE_URL}/servers/{name}"
        records.append(
            SmitheryServerModel(
                source=SOURCE,
                title=title,
                url=url,
                # A namespaced server (owner/slug) has a publisher; a top-level one is published under its own name.
                author=_text(server.get("namespace")) if slug else "",
                description=_text(server.get("description")),
                platform=SOURCE,
                rank=position,
                snapshot_at=snapshot_at,
                first_seen=stamps.get(first_seen_key(url, title)) or snapshot_at,
                qualified_name=name,
                use_count=int_or_none(server.get("useCount")),
                registry_rank=int_or_none(server.get("registryRank")),
                verified=server.get("verified") is True,
                by_smithery=server.get("bySmithery") is True,
                homepage=homepage,
                registered_at=datetime_or_none(server.get("createdAt")),
            ).model_dump(mode="json")
        )
    return records


RANKINGS: tuple[Ranking, ...] = (Ranking(stem="smithery_servers", label="Top 100 by use count", url=REGISTRY_URL, parse=parse_registry, build=build_records, model=SmitheryServerModel, accept=ACCEPT),)


def run(now: datetime | None = None, output_dir: str | Path | None = None) -> dict[str, int]:
    """Fetch the registry page and save it.

    Args:
        now: Time of the snapshot, for the records' dates; now (UTC) by default.
        output_dir: Where to write; the project's ``data/skills_mcp/`` by default.

    Returns:
        Records written (keyed by file stem). A 0 means the source gave nothing usable, and the previous file
        was left in place.

    Raises:
        RuntimeError: When the ranking could not be read or holds no server. Nothing was saved, and the previous
            file is left in place.
    """
    written = run_rankings(RANKINGS, source=SOURCE, now=now, output_dir=output_dir)
    report(SOURCE, written)
    fail_if_nothing_read(SOURCE, written)
    return written


def main() -> None:
    """Run the Smithery ETL."""
    logger.info("Starting Smithery ETL")
    try:
        run()
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        logger.error(f"Smithery ETL failed: {error_text(exc)}")  # the class and the status, never the message of a request error: it repeats the address (T-410); a local error keeps its message
        raise


if __name__ == "__main__":
    main()
