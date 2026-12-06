"""Linkly ETL — the Best 100 agent skills and the top skill repositories of LinklyAI/best-skills.

What the source gives (checked on 2026-12-01 with ``requests``: no key, no login, no browser):

- ``https://raw.githubusercontent.com/LinklyAI/best-skills/main/data/latest/rankings/`` holds plain CSV lists,
  refreshed every day: ``best-100.csv`` ranks skills across skills.sh, ClawHub and skillhub.cn by a composite
  ``wis`` score (popularity, momentum, buzz, maintenance, trust), and ``top-repos.csv`` ranks the GitHub
  repositories that publish skills by stars. The data is CC BY 4.0: credit to "Best Skills by Linkly AI" with a
  link to the repository (``ATTRIBUTION``, which the dashboard shows next to the lists).
- Per skill: its rank, key, name, platform, vendor, page on its registry (``url``; empty for SkillHub-only
  skills, which have no addressable page), the repository for skills.sh skills, an install command, a
  description (ClawHub and SkillHub give one, skills.sh none), the raw counters of each platform and ``wis``.
- Per repository: its rank, stars, stars gained in a day, last push, how many skills Linkly tracks in it, its
  topics and its rank change over seven days.

What it does not give: a date per skill (the lists are rebuilt daily; the record carries the snapshot date) and,
for about half of the Best 100, a page to link to. Changes made here: only the columns the record keeps are read.

A refused, empty or changed answer leaves the last good file in place (see ``common``), and a run that reads neither
list fails instead of exiting 0. Feeds the "Linkly" subtab of Skills & MCPs (T-141), one button per list. Two
requests per run.

Usage:
    uv run python -m src.etl.skills_mcp.linkly_etl

Output:
    data/skills_mcp/linkly_best_skills_latest.json, data/skills_mcp/linkly_top_repos_latest.json (+ a timestamped snapshot each)
"""

import csv
import io
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.etl.skills_mcp.common import Ranking, datetime_or_none, fail_if_nothing_read, first_seen_key, float_or_none, report, run_rankings
from src.etl.skills_mcp.common import text as _text
from src.exceptions.base import error_text
from src.models.skills_mcp import LinklyRepoModel, LinklySkillModel
from src.utils.logging import get_logger

logger = get_logger("src.etl.skills_mcp.linkly_etl")

SOURCE = "Linkly"
BASE_URL = "https://raw.githubusercontent.com/LinklyAI/best-skills/main/data/latest/rankings"
GITHUB_BASE_URL = "https://github.com"
ATTRIBUTION = "Best Skills by Linkly AI (https://github.com/LinklyAI/best-skills), CC BY 4.0"

# The platforms of the Best 100, as the dashboard names them.
PLATFORMS = {"skills.sh": "skills.sh", "clawhub": "ClawHub", "skillhub-cn": "skillhub.cn"}


def _rows(document: str) -> list[dict[str, str]]:
    """The rows of a CSV document, each keyed by its column; a document that is not the list gives no rows."""
    try:
        return [{key: value for key, value in row.items() if key is not None} for row in csv.DictReader(io.StringIO(document, newline=""))]
    except csv.Error:
        return []


def _int(value: str | None) -> int | None:
    """A whole number as the CSV writes it (digits, with an optional sign); empty or anything else is an unknown value."""
    raw = _text(value)
    return int(raw) if raw.lstrip("-").isdigit() else None


def parse_skills(document: str) -> list[dict[str, str]]:
    """The skills of one Best 100 document, in rank order, each row as the CSV writes it.

    A row without a usable ``skill`` is left out and counted; a skill listed twice is kept once.
    """
    entries: dict[str, dict[str, str]] = {}
    dropped = 0
    for row in _rows(document):
        skill = _text(row.get("skill"))
        if not skill:
            dropped += 1
            continue
        entries.setdefault(_text(row.get("skill_key")) or f"{_text(row.get('platform'))}:{skill}", row)
    if dropped:
        logger.warning(f"{dropped} linkly skill rows without a usable name were left out")
    return list(entries.values())


def parse_repos(document: str) -> list[dict[str, str]]:
    """The repositories of one top repositories document, in rank order, each row as the CSV writes it.

    A row without a usable ``repo`` is left out and counted; a repository listed twice is kept once.
    """
    entries: dict[str, dict[str, str]] = {}
    dropped = 0
    for row in _rows(document):
        repo = _text(row.get("repo"))
        if not repo:
            dropped += 1
            continue
        entries.setdefault(repo, row)
    if dropped:
        logger.warning(f"{dropped} linkly repository rows without a usable name were left out")
    return list(entries.values())


def build_skill_records(entries: list[dict[str, str]], *, snapshot_at: datetime, first_seen: dict[str, datetime] | None = None) -> list[dict[str, Any]]:
    """Turn the Best 100 rows into one stored record per skill, in rank order.

    Args:
        entries: Rows as ``parse_skills`` returns them.
        snapshot_at: When the document was read; a naive value is taken as UTC.
        first_seen: ``first_seen_key(url, title) -> first_seen`` of the previous file. A skill missing from it is
            detected at ``snapshot_at``.

    Returns:
        The records as the model serializes them. What the source leaves out stays empty.
    """
    snapshot_at = (snapshot_at if snapshot_at.tzinfo else snapshot_at.replace(tzinfo=UTC)).replace(microsecond=0)
    stamps = first_seen or {}
    records: list[dict[str, Any]] = []
    for row in entries:
        title = _text(row.get("skill"))
        # The skill's page on its registry; a skills.sh skill Linkly could not match to one links to its repository.
        url = _text(row.get("url")) or _text(row.get("repo_url"))
        platform = _text(row.get("platform"))
        records.append(
            LinklySkillModel(
                source=SOURCE,
                title=title,
                url=url,
                author=_text(row.get("vendor")),
                description=_text(row.get("description")),
                platform=PLATFORMS.get(platform, platform),
                rank=_int(row.get("rank")),
                snapshot_at=snapshot_at,
                first_seen=stamps.get(first_seen_key(url, title)) or snapshot_at,
                skill_key=_text(row.get("skill_key")),
                listing="best_100",
                skill=title,
                vendor=_text(row.get("vendor")),
                repository=_text(row.get("source_skillssh")),
                repo_url=_text(row.get("repo_url")),
                installs=_int(row.get("installs_skillssh")),
                downloads_clawhub=_int(row.get("downloads_clawhub")),
                downloads_skillhub=_int(row.get("downloads_skillhub_cn")),
                score=float_or_none(row.get("wis")),
                category=_text(row.get("category")),
                # Empty on the Best 100 itself (the list records it on its other rankings).
                rank_change_7d=_int(row.get("rank_change_7d")),
            ).model_dump(mode="json")
        )
    return records


def build_repo_records(entries: list[dict[str, str]], *, snapshot_at: datetime, first_seen: dict[str, datetime] | None = None) -> list[dict[str, Any]]:
    """Turn the top repositories rows into one stored record per repository, in rank order.

    Args:
        entries: Rows as ``parse_repos`` returns them.
        snapshot_at: When the document was read; a naive value is taken as UTC.
        first_seen: ``first_seen_key(url, title) -> first_seen`` of the previous file. A repository missing from it
            is detected at ``snapshot_at``.

    Returns:
        The records as the model serializes them. What the source leaves out stays empty.
    """
    snapshot_at = (snapshot_at if snapshot_at.tzinfo else snapshot_at.replace(tzinfo=UTC)).replace(microsecond=0)
    stamps = first_seen or {}
    records: list[dict[str, Any]] = []
    for row in entries:
        repository = _text(row.get("repo"))
        url = f"{GITHUB_BASE_URL}/{repository}"
        records.append(
            LinklyRepoModel(
                source=SOURCE,
                title=repository,
                url=url,
                author=repository.split("/")[0],
                platform="GitHub",
                rank=_int(row.get("rank")),
                snapshot_at=snapshot_at,
                first_seen=stamps.get(first_seen_key(url, repository)) or snapshot_at,
                repository=repository,
                stars=_int(row.get("stars")),
                # Empty for a repository that entered the list today.
                stars_1d=_int(row.get("stars_1d")),
                pushed_at=datetime_or_none(row.get("pushed_at")),
                skills_tracked=_int(row.get("skills_tracked")),
                topics=_topics(row.get("topics")),
                # ``new`` for a newcomer, which is not a change: unknown.
                rank_change_7d=_int(row.get("rank_change_7d")),
            ).model_dump(mode="json")
        )
    return records


def _topics(value: str | None) -> list[str]:
    """The topics of a repository as the CSV writes them, ``|``-separated."""
    return [topic for topic in _text(value).split("|") if topic] if _text(value) else []


RANKINGS: tuple[Ranking, ...] = (
    Ranking(stem="linkly_best_skills", label="Best 100 skills", url=f"{BASE_URL}/best-100.csv", parse=parse_skills, build=build_skill_records, model=LinklySkillModel),
    Ranking(stem="linkly_top_repos", label="Top skill repositories", url=f"{BASE_URL}/top-repos.csv", parse=parse_repos, build=build_repo_records, model=LinklyRepoModel),
)


def run(now: datetime | None = None, output_dir: str | Path | None = None) -> dict[str, int]:
    """Fetch both lists and save them.

    Args:
        now: Time of the snapshot, for the records' dates; now (UTC) by default.
        output_dir: Where to write; the project's ``data/skills_mcp/`` by default.

    Returns:
        Records written per list (keyed by file stem). A 0 means the source gave nothing usable, and the previous
        file was left in place.

    Raises:
        RuntimeError: When neither list could be read or holds a row. Nothing was saved, and the previous files
            are left in place.
    """
    written = run_rankings(RANKINGS, source=SOURCE, now=now, output_dir=output_dir)
    report(SOURCE, written)
    fail_if_nothing_read(SOURCE, written)
    return written


def main() -> None:
    """Run the Linkly ETL."""
    logger.info("Starting Linkly ETL")
    try:
        run()
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        logger.error(f"Linkly ETL failed: {error_text(exc)}")  # the class and the status, never the message of a request error: it repeats the address (T-410); a local error keeps its message
        raise


if __name__ == "__main__":
    main()
