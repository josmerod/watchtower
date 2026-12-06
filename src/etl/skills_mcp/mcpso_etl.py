"""mcp.so ETL — the Top 100 MCP servers of mcp.so, one record per server.

What the source gives (checked on 2026-12-01 with ``requests``: no key, no login, no browser):

- ``https://mcp.so/rankings/servers`` is one HTML page, "The top 100 reviewed MCP servers, ranked by search
  demand (50%), GitHub stars (35%) and mcp.so quality checks (15%)", computed live from the directory and dated
  in the page itself ("data as of YYYY-MM-DD"). It carries the ranking twice: a JSON-LD ``ItemList`` (position,
  name and the server's page) and one card per server (its badge with the rank, the name, the owner, a
  description, the searches per month, the GitHub stars and the composite score, each rounded as the page shows
  it: ``12.1K``).
- A server's page is ``https://mcp.so/servers/<slug>``.

What it does not give: an exact count (everything is rounded), a repository address, or a date per server; the
record carries the day the page says its figures are of. ``robots.txt`` disallows ``/api/``, ``/search`` and
query strings, none of which this reads.

The parser reads the two halves independently and joins them on the server's slug, so a redesign that drops one
still leaves the other. A refused, empty or changed answer leaves the last good file in place (see ``common``), and
a run that reads nothing fails instead of exiting 0. Feeds the "mcp.so" subtab of Skills & MCPs (T-141). One
request per run.

Usage:
    uv run python -m src.etl.skills_mcp.mcpso_etl

Output:
    data/skills_mcp/mcpso_top_servers_latest.json (+ a timestamped snapshot)
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from src.etl.skills_mcp.common import Ranking, fail_if_nothing_read, first_seen_key, int_or_none, report, run_rankings
from src.etl.skills_mcp.common import text as _text
from src.exceptions.base import error_text
from src.models.skills_mcp import McpSoServerModel
from src.utils.logging import get_logger

logger = get_logger("src.etl.skills_mcp.mcpso_etl")

SOURCE = "mcp.so"
RANKING_URL = "https://mcp.so/rankings/servers"
BASE_URL = "https://mcp.so"

# A card links to the server's page, as a path.
_SERVER_PAGE = re.compile(r"^/servers/([^/?#]+)$")
# "12.1K/mo searches", "850/mo searches".
_SEARCHES = re.compile(r"([\d.]+[KM]?)\s*/\s*mo\s+searches", re.IGNORECASE)
# "data as of 2026-12-01".
_DATA_AS_OF = re.compile(r"data as of (\d{4}-\d{2}-\d{2})")
# "12.1K", "1.2M", "850".
_COUNT = re.compile(r"^([\d.]+)\s*([KM])?$", re.IGNORECASE)
_MULTIPLIERS = {"k": 10**3, "m": 10**6}
# The star icon of a card's stars figure.
_STAR_ICON = "lucide-star"


def count_or_none(value: Any) -> int | None:
    """A count as the page rounds it (``12.1K``, ``1.2M``, ``850``); anything else is an unknown value."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    match = _COUNT.fullmatch(_text(value))
    if not match:
        return None
    return round(float(match.group(1)) * _MULTIPLIERS.get((match.group(2) or "").lower(), 1))


def data_as_of(html: str) -> str:
    """The day the page says its figures are of, as ``YYYY-MM-DD``; empty when it does not say."""
    match = _DATA_AS_OF.search(html)
    return match.group(1) if match else ""


def _slug(address: Any) -> str:
    """The slug of a server's page: the last stretch of its path."""
    return urlparse(_text(address)).path.rstrip("/").rsplit("/", 1)[-1]


def _list_items(soup: BeautifulSoup) -> dict[str, dict[str, Any]]:
    """The servers of the page's JSON-LD ``ItemList``, keyed by slug: position, name and page address."""
    items: dict[str, dict[str, Any]] = {}
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            document = json.loads(script.string or script.get_text())
        except ValueError:
            continue
        if not isinstance(document, dict) or document.get("@type") != "ItemList" or not isinstance(document.get("itemListElement"), list):
            continue
        for element in document["itemListElement"]:
            if not isinstance(element, dict):
                continue
            slug = _slug(element.get("url"))
            if slug:
                items[slug] = {"position": int_or_none(element.get("position")), "name": _text(element.get("name")), "url": _text(element.get("url"))}
    return items


# What a card gives, before one is read: the keys every entry carries, empty.
_EMPTY_CARD: dict[str, Any] = {"rank": None, "name": "", "owner": "", "description": "", "searches": "", "stars": "", "score": None}


def _card(anchor: Tag) -> dict[str, Any] | None:
    """What one card of the ranking says, or ``None`` for a link to a server's page that is not a card."""
    heading = anchor.find("h3")
    if heading is None:
        return None
    owner = heading.find_next_sibling("span")
    paragraph = anchor.find("p")
    star = anchor.find("svg", class_=_STAR_ICON)
    searches = _SEARCHES.search(anchor.get_text(" ", strip=True))
    # The composite score sits in the card's last box.
    score: int | None = None
    for box in reversed(anchor.find_all("div", recursive=False)):
        if box.get_text(strip=True).isdigit():
            score = int(box.get_text(strip=True))
            break
    badge = next((child for child in anchor.find_all("span", recursive=False) if child.get_text(strip=True).isdigit()), None)
    return {
        "rank": int(badge.get_text(strip=True)) if badge else None,
        "name": heading.get_text(strip=True),
        "owner": _text(owner.get_text()) if isinstance(owner, Tag) else "",
        "description": _text(paragraph.get_text()) if isinstance(paragraph, Tag) else "",
        "searches": searches.group(1) if searches else "",
        "stars": _text(star.parent.get_text(strip=True)) if isinstance(star, Tag) and isinstance(star.parent, Tag) else "",
        "score": score,
    }


def _cards(soup: BeautifulSoup) -> dict[str, dict[str, Any]]:
    """The cards of the ranking, keyed by slug."""
    cards: dict[str, dict[str, Any]] = {}
    for anchor in soup.find_all("a", href=_SERVER_PAGE):
        slug = _slug(anchor.get("href"))
        card = _card(anchor) if slug else None
        if card:
            cards[slug] = card
    return cards


def parse_ranking(html: str) -> list[dict[str, Any]]:
    """The servers of one Top 100 page, by rank: what the JSON-LD list and the cards give, joined on the slug.

    The list is the ranking of record; a card without a list item is kept with the rank of its badge. An entry
    carries the two halves merged (the card wins for what it shows), plus ``slug``, ``position``, ``name``,
    ``url`` and ``dataAsOf``. A page with neither gives an empty list.
    """
    soup = BeautifulSoup(html, "html.parser")
    listed, cards = _list_items(soup), _cards(soup)
    as_of = data_as_of(html)
    entries: list[dict[str, Any]] = []
    for order, slug in enumerate([*listed, *(slug for slug in cards if slug not in listed)], start=1):
        item, card = listed.get(slug, {}), cards.get(slug, {})
        entries.append(
            {
                **_EMPTY_CARD,
                **card,
                "slug": slug,
                "position": item.get("position") or card.get("rank") or order,
                "name": card.get("name") or item.get("name") or slug,
                "url": item.get("url") or f"{BASE_URL}/servers/{slug}",
                "dataAsOf": as_of,
            }
        )
    return sorted(entries, key=lambda entry: entry["position"])


def build_records(entries: list[dict[str, Any]], *, snapshot_at: datetime, first_seen: dict[str, datetime] | None = None) -> list[dict[str, Any]]:
    """Turn the page's entries into one stored record per server, by rank.

    Args:
        entries: Entries as ``parse_ranking`` returns them.
        snapshot_at: When the page was read; a naive value is taken as UTC.
        first_seen: ``first_seen_key(url, title) -> first_seen`` of the previous file. A server missing from it
            is detected at ``snapshot_at``.

    Returns:
        The records as the model serializes them. What the source leaves out stays empty.
    """
    snapshot_at = (snapshot_at if snapshot_at.tzinfo else snapshot_at.replace(tzinfo=UTC)).replace(microsecond=0)
    stamps = first_seen or {}
    records: list[dict[str, Any]] = []
    for entry in entries:
        slug = _text(entry.get("slug"))
        url = _text(entry.get("url")) or f"{BASE_URL}/servers/{slug}"
        title = _text(entry.get("name")) or slug
        records.append(
            McpSoServerModel(
                source=SOURCE,
                title=title,
                url=url,
                author=_text(entry.get("owner")),
                description=_text(entry.get("description")),
                platform=SOURCE,
                rank=int_or_none(entry.get("position")),
                snapshot_at=snapshot_at,
                first_seen=stamps.get(first_seen_key(url, title)) or snapshot_at,
                slug=slug,
                searches_per_month=count_or_none(entry.get("searches")),
                stars=count_or_none(entry.get("stars")),
                score=int_or_none(entry.get("score")),
                data_as_of=_text(entry.get("dataAsOf")),
            ).model_dump(mode="json")
        )
    return records


RANKINGS: tuple[Ranking, ...] = (Ranking(stem="mcpso_top_servers", label="Top 100", url=RANKING_URL, parse=parse_ranking, build=build_records, model=McpSoServerModel),)


def run(now: datetime | None = None, output_dir: str | Path | None = None) -> dict[str, int]:
    """Fetch the Top 100 page and save it.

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
    """Run the mcp.so ETL."""
    logger.info("Starting mcp.so ETL")
    try:
        run()
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        logger.error(f"mcp.so ETL failed: {error_text(exc)}")  # the class and the status, never the message of a request error: it repeats the address (T-410); a local error keeps its message
        raise


if __name__ == "__main__":
    main()
