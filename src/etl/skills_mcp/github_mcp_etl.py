"""GitHub MCP Registry ETL — the MCP servers github.com/mcp lists, best starred first, one record per server.

What the source gives (checked on 2026-12-01 with ``requests``: no key, no login, no browser):

- ``https://github.com/mcp`` is a React page whose HTML embeds its first page of data in a
  ``<script type="application/json" data-target="react-app.embeddedData">`` block:
  ``payload.mcpRegistryRoute.serversData`` holds ``servers`` and ``metadata`` (``count``, ``total``,
  ``total_pages``). The page orders the servers by stars; the registry listed 922 that day, of which the block
  carries the first 30.
- Per server: its name in the registry (``io.github.<owner>/<repo>``), a display name, a description, the
  repository and its URL (the server can live in a folder of a larger repository), the stars, the primary
  language, the license, the topics, the last push and the last update.
- In a field it calls ``created_at`` the source stores the server's version: it is kept as ``version``.

What it does not give: the other pages (the page loads them in the browser; no link of the HTML answers them),
so this is the top 30 by stars, not the whole registry. The item links to the repository, which is where the
server is installed from. ``github.com`` robots.txt does not disallow ``/mcp``.

A refused, empty or changed answer leaves the last good file in place (see ``common``), and a run that reads nothing
fails instead of exiting 0. Feeds the "GitHub MCP" subtab of Skills & MCPs (T-141). One request per run.

Usage:
    uv run python -m src.etl.skills_mcp.github_mcp_etl

Output:
    data/skills_mcp/github_mcp_registry_latest.json (+ a timestamped snapshot)
"""

import html
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from src.etl.skills_mcp.common import Ranking, datetime_or_none, fail_if_nothing_read, first_seen_key, int_or_none, report, run_rankings
from src.etl.skills_mcp.common import text as _text
from src.exceptions.base import error_text
from src.models.skills_mcp import GithubMcpServerModel
from src.utils.logging import get_logger

logger = get_logger("src.etl.skills_mcp.github_mcp_etl")

SOURCE = "GitHub MCP"
REGISTRY_URL = "https://github.com/mcp"
GITHUB_BASE_URL = "https://github.com"

# The embedded data block of a GitHub React page.
_EMBEDDED_TARGET = "react-app.embeddedData"


def embedded_payload(page: str) -> dict[str, Any]:
    """The decoded embedded data block of a GitHub page; ``{}`` when the page has none that decodes."""
    soup = BeautifulSoup(page, "html.parser")
    for block in soup.find_all("script", attrs={"type": "application/json", "data-target": _EMBEDDED_TARGET}):
        raw = block.get_text()
        for candidate in (raw, html.unescape(raw)):
            try:
                document = json.loads(candidate)
            except ValueError:
                continue
            if isinstance(document, dict):
                return document
    return {}


def parse_registry_page(page: str) -> list[dict[str, Any]]:
    """The servers of one registry page, best starred first, each carrying ``fullName`` and ``listedTotal``.

    A server without a usable name (``full_name``, ``name`` or ``id``) is left out and counted; one listed twice
    is kept once. A page without the block, or without a list of servers, gives an empty list.
    """
    document = embedded_payload(page)
    payload = document.get("payload")
    route = payload.get("mcpRegistryRoute") if isinstance(payload, dict) else None
    data = route.get("serversData") if isinstance(route, dict) else None
    servers = data.get("servers") if isinstance(data, dict) else None
    metadata = data.get("metadata") if isinstance(data, dict) else None
    total = int_or_none(metadata.get("total")) if isinstance(metadata, dict) else None
    entries: dict[str, dict[str, Any]] = {}
    dropped = 0
    for server in servers if isinstance(servers, list) else []:
        name = (_text(server.get("full_name")) or _text(server.get("name")) or _text(server.get("id"))) if isinstance(server, dict) else ""
        if not name:
            dropped += 1
            continue
        entries.setdefault(name, {**server, "fullName": name, "listedTotal": total})
    if dropped:
        logger.warning(f"{dropped} github mcp servers without a usable name were left out")
    return list(entries.values())


def build_records(entries: list[dict[str, Any]], *, snapshot_at: datetime, first_seen: dict[str, datetime] | None = None) -> list[dict[str, Any]]:
    """Turn the page's servers into one stored record per server, by rank.

    Args:
        entries: Servers as ``parse_registry_page`` returns them.
        snapshot_at: When the page was read; a naive value is taken as UTC.
        first_seen: ``first_seen_key(url, title) -> first_seen`` of the previous file. A server missing from it
            is detected at ``snapshot_at``.

    Returns:
        The records as the model serializes them. What the source leaves out stays empty.
    """
    snapshot_at = (snapshot_at if snapshot_at.tzinfo else snapshot_at.replace(tzinfo=UTC)).replace(microsecond=0)
    stamps = first_seen or {}
    records: list[dict[str, Any]] = []
    for position, server in enumerate(entries, start=1):
        repository = _text(server.get("name_with_owner"))
        url = _text(server.get("url")) or (f"{GITHUB_BASE_URL}/{repository}" if repository else "")
        title = _text(server.get("display_name")) or _text(server.get("name")) or repository or _text(server.get("fullName"))
        topics = server.get("topics")
        records.append(
            GithubMcpServerModel(
                source=SOURCE,
                title=title,
                url=url,
                author=repository.split("/")[0] if repository else "",
                description=_text(server.get("description")),
                platform=SOURCE,
                rank=position,
                snapshot_at=snapshot_at,
                first_seen=stamps.get(first_seen_key(url, title)) or snapshot_at,
                registry_name=_text(server.get("fullName")),
                repository=repository,
                version=_text(server.get("created_at")),
                stars=int_or_none(server.get("stargazer_count")),
                language=_text(server.get("primary_language")),
                license=_text(server.get("license")),
                topics=[topic for topic in (_text(value) for value in topics) if topic] if isinstance(topics, list) else [],
                pushed_at=datetime_or_none(server.get("pushed_at")),
                repo_updated_at=datetime_or_none(server.get("updated_at")),
                listed_total=int_or_none(server.get("listedTotal")),
            ).model_dump(mode="json")
        )
    return records


RANKINGS: tuple[Ranking, ...] = (Ranking(stem="github_mcp_registry", label="Registry by stars", url=REGISTRY_URL, parse=parse_registry_page, build=build_records, model=GithubMcpServerModel),)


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
    """Run the GitHub MCP Registry ETL."""
    logger.info("Starting GitHub MCP Registry ETL")
    try:
        run()
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        logger.error(f"GitHub MCP Registry ETL failed: {error_text(exc)}")  # the class and the status, never the message of a request error: it repeats the address (T-410); a local error keeps its message
        raise


if __name__ == "__main__":
    main()
