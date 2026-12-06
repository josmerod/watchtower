"""skills.sh ETL — the three rankings of skills.sh, one record per skill.

What the source gives (checked on 2026-12-01 with ``requests``: no key, no login, no browser):

- ``https://www.skills.sh/`` is a Next.js page whose HTML embeds the ranking as a React Server Components payload:
  ``self.__next_f.push([1, "…"])`` strings, one of which carries ``"initialSkills"``, an object per skill, next to
  ``totalSkills``, ``allTimeTotal`` and the name of the view.
- One page per ranking: ``/trending`` (installs of the last 24 hours; the site's own label is "Trending (24h)"),
  ``/hot`` (installs of the last hour: "compare the last hour to the same hour yesterday") and ``/`` (installs
  since the beginning). Each answers the first 600 skills, best first.
- Per skill: the repository or site it is published from (``source``: ``owner/repo`` or a domain), its id and name,
  its installs in the ranking, and on Hot the installs of the same hour yesterday and the change; on All time the
  installs of the last eight weeks; and whether skills.sh marks it official.

What it does not give: a description and a publication date. The record carries the date of the snapshot
(``snapshot_at``) and ``first_seen``, the first run that saw the skill on a skills.sh list, kept from the previous
file. A skill's page is ``https://www.skills.sh/<owner>/<repo>/<skillId>`` for a repository and
``https://www.skills.sh/site/<domain>/<skillId>`` for a site, as the page links them.

A refused, empty or changed answer leaves the last good file in place (see ``common``), and a run that reads not one
ranking fails instead of exiting 0. Feeds the "skills.sh" subtab of Skills & MCPs (T-141). Three requests per run,
a pause between each.

Usage:
    uv run python -m src.etl.skills_mcp.skills_sh_etl

Output:
    data/skills_mcp/skills_sh_<period>_latest.json (+ a timestamped snapshot per period)
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from src.etl.skills_mcp.common import Ranking, fail_if_nothing_read, first_seen_key, int_or_none, report, run_rankings
from src.etl.skills_mcp.common import text as _text
from src.exceptions.base import error_text
from src.models.skills_mcp import SkillsShPeriod, SkillsShSkillModel
from src.utils.logging import get_logger

logger = get_logger("src.etl.skills_mcp.skills_sh_etl")

SOURCE = "skills.sh"
BASE_URL = "https://www.skills.sh"

# Path of each ranking on the site.
PERIOD_PATHS: dict[SkillsShPeriod, str] = {"trending": "/trending", "hot": "/hot", "all_time": "/"}
PERIOD_LABELS: dict[SkillsShPeriod, str] = {"trending": "Trending (24 h)", "hot": "Hot", "all_time": "All time"}

# The three rankings, one request each and per cycle.
FETCH_PERIODS: tuple[SkillsShPeriod, ...] = ("trending", "hot", "all_time")

# Start of the inline scripts that carry the React Server Components payload.
_FLIGHT_PUSH = "self.__next_f.push([1,"
# The prop the list component receives: the ranking, one object per skill.
_INITIAL_SKILLS = '"initialSkills":'
# "owner/repo": both parts filled in, no whitespace. Anything else is a site (a domain).
_REPOSITORY = re.compile(r"^[^\s/]+/[^\s/]+$")


def flight_chunks(html: str) -> list[str]:
    """Decode the page's ``self.__next_f.push([1, "…"])`` strings, in order.

    Each one is a JSON string literal, so the payload reads with the JSON decoder. A push that does not decode is
    skipped.
    """
    decoder = json.JSONDecoder()
    chunks: list[str] = []
    position = 0
    while (start := html.find(_FLIGHT_PUSH, position)) != -1:
        start += len(_FLIGHT_PUSH)
        while start < len(html) and html[start] in " \t\r\n":
            start += 1
        try:
            chunk, position = decoder.raw_decode(html, start)
        except ValueError:
            position = start
            continue
        if isinstance(chunk, str):
            chunks.append(chunk)
    return chunks


def page_props(chunks: list[str]) -> dict[str, Any]:
    """The props object that carries ``initialSkills``: the list and what the page says around it.

    The payload is not one JSON document: the object is a prop among others, so it is decoded where
    ``"initialSkills":`` is found. ``{}`` when no push carries it.
    """
    decoder = json.JSONDecoder()
    for chunk in chunks:
        at = chunk.find(_INITIAL_SKILLS)
        if at == -1:
            continue
        start = chunk.rfind("{", 0, at)
        if start == -1:
            continue
        try:
            props, _ = decoder.raw_decode(chunk, start)
        except ValueError:
            continue
        if isinstance(props, dict) and isinstance(props.get("initialSkills"), list):
            return props
    return {}


def extract_initial_skills(chunks: list[str]) -> list[dict[str, Any]]:
    """The skills of the ranking the page hands its list component, as the source's objects, in page order.

    An entry without a usable ``skillId`` is left out and counted; a skill listed twice is kept once.
    """
    entries: dict[str, dict[str, Any]] = {}
    dropped = 0
    for entry in page_props(chunks).get("initialSkills") or []:
        skill_id = _text(entry.get("skillId")) if isinstance(entry, dict) else ""
        if not skill_id:
            dropped += 1
            continue
        entries.setdefault(f"{_text(entry.get('source'))}/{skill_id}", entry)
    if dropped:
        logger.warning(f"{dropped} skills.sh entries without a usable skill id were left out")
    return list(entries.values())


def parse_skills_sh_page(html: str) -> list[dict[str, Any]]:
    """The skills of one ranking page, in the page's (rank) order."""
    return extract_initial_skills(flight_chunks(html))


def skill_url(origin: str, skill_id: str) -> str:
    """The page of a skill, as skills.sh links it: under its repository, or under ``/site/`` for a site."""
    repository = origin if _REPOSITORY.fullmatch(origin) else ""
    return f"{BASE_URL}/{repository or f'site/{origin}'}/{quote(skill_id, safe='')}"


def build_records(entries: list[dict[str, Any]], period: SkillsShPeriod, *, snapshot_at: datetime, first_seen: dict[str, datetime] | None = None) -> list[dict[str, Any]]:
    """Turn the page's entries into one stored record per skill, in page order.

    Args:
        entries: Entries as ``parse_skills_sh_page`` returns them.
        period: The ranking they come from.
        snapshot_at: When the page was read; a naive value is taken as UTC.
        first_seen: ``url -> first_seen`` of the previous file. A skill missing from it is detected at ``snapshot_at``.

    Returns:
        The records as the model serializes them. What the source leaves out stays empty.
    """
    snapshot_at = (snapshot_at if snapshot_at.tzinfo else snapshot_at.replace(tzinfo=UTC)).replace(microsecond=0)
    stamps = first_seen or {}
    records: list[dict[str, Any]] = []
    for position, entry in enumerate(entries, start=1):
        skill_id = _text(entry.get("skillId"))
        origin = _text(entry.get("source"))
        repository = origin if _REPOSITORY.fullmatch(origin) else ""
        url = skill_url(origin, skill_id)
        title = _text(entry.get("name")) or skill_id
        weekly = entry.get("weeklyInstalls")
        records.append(
            SkillsShSkillModel(
                source=SOURCE,
                title=title,
                url=url,
                author=repository.split("/")[0] if repository else origin,
                platform=SOURCE,
                rank=position,
                snapshot_at=snapshot_at,
                first_seen=stamps.get(first_seen_key(url, title)) or snapshot_at,
                skill_id=skill_id,
                repository=repository,
                period=period,
                installs=int_or_none(entry.get("installs")),
                installs_yesterday=int_or_none(entry.get("installsYesterday")),
                change=int_or_none(entry.get("change")),
                weekly_installs=[count for count in (int_or_none(value) for value in weekly) if count is not None] if isinstance(weekly, list) else [],
                is_official=entry.get("isOfficial") is True,
            ).model_dump(mode="json")
        )
    return records


def _ranking(period: SkillsShPeriod) -> Ranking:
    return Ranking(
        stem=f"skills_sh_{period}",
        label=PERIOD_LABELS[period],
        url=f"{BASE_URL}{PERIOD_PATHS[period]}",
        parse=parse_skills_sh_page,
        build=lambda entries, snapshot_at, first_seen: build_records(entries, period, snapshot_at=snapshot_at, first_seen=first_seen),
        model=SkillsShSkillModel,
    )


RANKING_BY_PERIOD: dict[SkillsShPeriod, Ranking] = {period: _ranking(period) for period in FETCH_PERIODS}
RANKINGS: tuple[Ranking, ...] = tuple(RANKING_BY_PERIOD[period] for period in FETCH_PERIODS)


def run(now: datetime | None = None, periods: tuple[SkillsShPeriod, ...] = FETCH_PERIODS, output_dir: str | Path | None = None) -> dict[str, int]:
    """Fetch every ranking and save it.

    Args:
        now: Time of the snapshot, for the records' dates; now (UTC) by default.
        periods: The rankings to fetch, in order.
        output_dir: Where to write; the project's ``data/skills_mcp/`` by default.

    Returns:
        Records written per ranking (keyed by file stem). A 0 means the source gave nothing usable, and the
        previous file was left in place.

    Raises:
        RuntimeError: When not one ranking could be read or holds a skill. Nothing was saved, and the previous
            files are left in place.
    """
    written = run_rankings(tuple(RANKING_BY_PERIOD[period] for period in periods), source=SOURCE, now=now, output_dir=output_dir)
    report(SOURCE, written)
    fail_if_nothing_read(SOURCE, written)
    return written


def main() -> None:
    """Run the skills.sh ETL."""
    logger.info("Starting skills.sh ETL")
    try:
        run()
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        logger.error(f"skills.sh ETL failed: {error_text(exc)}")  # the class and the status, never the message of a request error: it repeats the address (T-410); a local error keeps its message
        raise


if __name__ == "__main__":
    main()
