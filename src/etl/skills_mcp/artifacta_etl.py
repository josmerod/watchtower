"""artifacta ETL — the Top 100 MCP servers of artifacta.io, one record per server.

What the source gives (checked on 2026-12-01 with ``requests``: no key, no login, no browser):

- ``https://artifacta.io/mcp-leaderboard/data.json`` answers a JSON document (the leaderboard page advertises it as
  a dataset): ``generated_at``, the source it was built from (the official MCP registry), the weights, and
  ``servers``, the 100 ranked ones. It is regenerated every other day; ``robots.txt`` allows it.
- Per server: its rank and score (stars 60 %, npm weekly downloads 25 %, recency 15 %), the name it has in the
  official registry, a display name, a description, the repository and its stars, the npm package and its weekly
  downloads, and the last push.

What it does not give: the 14,152 servers it ranks beyond the first hundred, or the 39,214 it saw. A server
without an npm package has ``null`` there, which the record keeps as empty values.

A refused, empty or changed answer leaves the last good file in place (see ``common``), and a run that reads nothing
fails instead of exiting 0. Feeds the "Artifacta" subtab of Skills & MCPs (T-141). One request per run.

Usage:
    uv run python -m src.etl.skills_mcp.artifacta_etl

Output:
    data/skills_mcp/artifacta_top_servers_latest.json (+ a timestamped snapshot)
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.etl.skills_mcp.common import Ranking, datetime_or_none, fail_if_nothing_read, first_seen_key, float_or_none, int_or_none, report, run_rankings
from src.etl.skills_mcp.common import text as _text
from src.exceptions.base import error_text
from src.models.skills_mcp import ArtifactaServerModel
from src.utils.logging import get_logger

logger = get_logger("src.etl.skills_mcp.artifacta_etl")

SOURCE = "Artifacta"
DATA_URL = "https://artifacta.io/mcp-leaderboard/data.json"
ACCEPT = "application/json"
GITHUB_BASE_URL = "https://github.com"

# "owner/repo": both parts filled in, no whitespace.
_REPOSITORY = re.compile(r"^[^\s/]+/[^\s/]+$")


def parse_leaderboard(document: str) -> list[dict[str, Any]]:
    """The servers of one leaderboard document, by rank, each carrying ``generatedAt`` and ``serversRanked`` of the document.

    A server without a usable ``repo`` is left out and counted; one listed twice is kept once. A document without
    a list of servers gives an empty list; one that is not JSON raises ``ValueError``, which the run loop takes as
    no ranking.
    """
    data = json.loads(document)
    servers = data.get("servers") if isinstance(data, dict) else None
    stats = data.get("stats") if isinstance(data, dict) else None
    generated_at = _text(data.get("generated_at")) if isinstance(data, dict) else ""
    ranked = int_or_none(stats.get("servers_ranked")) if isinstance(stats, dict) else None
    entries: dict[str, dict[str, Any]] = {}
    dropped = 0
    for server in servers if isinstance(servers, list) else []:
        repository = _text(server.get("repo")) if isinstance(server, dict) else ""
        if not _REPOSITORY.fullmatch(repository):
            dropped += 1
            continue
        entries.setdefault(repository, {**server, "generatedAt": generated_at, "serversRanked": ranked})
    if dropped:
        logger.warning(f"{dropped} artifacta servers without a usable repository were left out")
    return sorted(entries.values(), key=lambda entry: int_or_none(entry.get("rank")) or 0)


def build_records(entries: list[dict[str, Any]], *, snapshot_at: datetime, first_seen: dict[str, datetime] | None = None) -> list[dict[str, Any]]:
    """Turn the leaderboard's servers into one stored record per server, by rank.

    Args:
        entries: Servers as ``parse_leaderboard`` returns them.
        snapshot_at: When the document was read; a naive value is taken as UTC.
        first_seen: ``url -> first_seen`` of the previous file. A server missing from it is detected at ``snapshot_at``.

    Returns:
        The records as the model serializes them. What the source leaves out stays empty.
    """
    snapshot_at = (snapshot_at if snapshot_at.tzinfo else snapshot_at.replace(tzinfo=UTC)).replace(microsecond=0)
    stamps = first_seen or {}
    records: list[dict[str, Any]] = []
    for server in entries:
        repository = _text(server.get("repo"))
        url = _text(server.get("repo_url")) or f"{GITHUB_BASE_URL}/{repository}"
        title = _text(server.get("display_name")) or _text(server.get("name"))
        records.append(
            ArtifactaServerModel(
                source=SOURCE,
                title=title,
                url=url,
                author=repository.split("/")[0],
                description=_text(server.get("description")),
                platform=SOURCE,
                rank=int_or_none(server.get("rank")),
                snapshot_at=snapshot_at,
                first_seen=stamps.get(first_seen_key(url, title)) or snapshot_at,
                registry_name=_text(server.get("name")),
                repository=repository,
                stars=int_or_none(server.get("stars")),
                npm_package=_text(server.get("npm_package")),
                weekly_downloads=int_or_none(server.get("weekly_downloads")),
                pushed_at=datetime_or_none(server.get("pushed_at")),
                score=float_or_none(server.get("score")),
                generated_at=datetime_or_none(server.get("generatedAt")),
            ).model_dump(mode="json")
        )
    return records


RANKINGS: tuple[Ranking, ...] = (Ranking(stem="artifacta_top_servers", label="Top 100", url=DATA_URL, parse=parse_leaderboard, build=build_records, model=ArtifactaServerModel, accept=ACCEPT),)


def run(now: datetime | None = None, output_dir: str | Path | None = None) -> dict[str, int]:
    """Fetch the leaderboard document and save it.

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
    """Run the artifacta ETL."""
    logger.info("Starting artifacta ETL")
    try:
        run()
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        logger.error(f"artifacta ETL failed: {error_text(exc)}")  # the class and the status, never the message of a request error: it repeats the address (T-410); a local error keeps its message
        raise


if __name__ == "__main__":
    main()
