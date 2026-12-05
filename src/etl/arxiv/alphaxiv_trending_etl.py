"""alphaXiv trending papers ETL — keyless (T-355).

alphaXiv (https://www.alphaxiv.org/) is an arXiv overlay: discussion and highlights over arXiv papers, with a
trending feed. Its legacy API and its RSS feeds answer 404 since 2026-12; what stays readable without an account
is the home page, which is server-rendered and carries the trending list as JSON-LD: a schema.org ``ItemList``
named "Trending Papers", about twenty ``Article`` nodes with title, abstract, authors, publication date, views
and likes. Most of them are arXiv papers; a few are blog posts or organisation reports.

The markup is undocumented and has no SLA: a page that no longer carries the list fails the run, and the previous
file stays as it was. Surfaces as the "💬 alphaXiv" subtab of the ArXiv Research tab; each paper links to
alphaXiv's own page of it (the discussion), and ``id`` is its arXiv address when it has one.

Usage:
    uv run python -m src.etl.arxiv.alphaxiv_trending_etl

Output:
    data/arxiv/alphaxiv_trending_latest.json
"""

from __future__ import annotations

import html
import json
import os
import re
from typing import Any

import requests

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.exceptions.etl import ETLError
from src.utils.datetime_utils import utc_now
from src.utils.file_system import ensure_directories, get_project_root
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("src.etl.arxiv.alphaxiv_trending_etl")

ETL_NAME = "alphaxiv_trending"
ALPHAXIV_HOME_URL = "https://www.alphaxiv.org/"
ALPHAXIV_ABS_URL = "https://www.alphaxiv.org/abs/"
ARXIV_ABS_URL = "https://arxiv.org/abs/"
TRENDING_LIST_NAME = "Trending Papers"
REQUEST_TIMEOUT_SECONDS = 30
# The page lists about twenty papers; fewer than this means the list is being read wrong, not that it shrank.
MIN_TRENDING_PAPERS = 5
OUTPUT_FILENAME = "alphaxiv_trending_latest.json"

_JSON_LD_BLOCK = re.compile(r"<script\b[^>]*type\s*=\s*[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", re.S)
_ARXIV_ID = re.compile(r"\d{4}\.\d{4,5}(v\d+)?")


def _request_home_page() -> str:
    """GET the home page once; a failed request raises ``requests.RequestException``."""
    response = requests.get(ALPHAXIV_HOME_URL, headers={"User-Agent": SCRAPER_BRANDED_USER_AGENT}, timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.text


# Transient network errors are retried by the shared policy (four attempts, then the error is raised again): a run
# that cannot read the page fails instead of writing an empty list over the previous one.
fetch_home_page = with_retry(_request_home_page)


def _json_ld_nodes(page_html: str) -> list[Any]:
    """Every node of the JSON-LD blocks of the page: a ``@graph`` is expanded, a block that is a list is taken as it is."""
    nodes: list[Any] = []
    for block in _JSON_LD_BLOCK.findall(page_html):
        try:
            data = json.loads(block)
        except ValueError:
            logger.warning("A JSON-LD block of the alphaXiv home page is not valid JSON; skipped")
            continue
        if isinstance(data, dict) and isinstance(data.get("@graph"), list):
            nodes.extend(data["@graph"])
        elif isinstance(data, list):
            nodes.extend(data)
        else:
            nodes.append(data)
    return nodes


def _names(value: Any) -> list[str]:
    """The author names of an article: a list of persons, one person or a list of names."""
    if isinstance(value, dict | str):
        value = [value]
    names: list[str] = []
    for author in value if isinstance(value, list) else []:
        name = author.get("name") if isinstance(author, dict) else author
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return names


def _interaction(statistics: Any, action: str) -> int:
    """The ``userInteractionCount`` of one interaction of an article (``ViewAction`` or ``LikeAction``); 0 when it carries none."""
    for statistic in statistics if isinstance(statistics, list) else []:
        if not isinstance(statistic, dict):
            continue
        kind = statistic.get("interactionType")
        labels = {kind.get("@type"), kind.get("url")} if isinstance(kind, dict) else {kind}
        if any(str(label).rsplit("/", 1)[-1] == action for label in labels if label):
            count = statistic.get("userInteractionCount")
            return count if isinstance(count, int) and not isinstance(count, bool) else 0
    return 0


def trending_articles(page_html: str) -> list[dict[str, Any]]:
    """The articles of the trending list, in the order of the page; raises ``ETLError`` when the page carries no such list."""
    lists = [node for node in _json_ld_nodes(page_html) if isinstance(node, dict) and node.get("@type") == "ItemList"]
    # The list is taken by its name when the page carries another one; by its articles otherwise.
    for node in sorted(lists, key=lambda node: node.get("name") != TRENDING_LIST_NAME):
        articles = []
        for element in node.get("itemListElement") or []:
            article = element.get("item") if isinstance(element, dict) and isinstance(element.get("item"), dict) else element
            if isinstance(article, dict) and str(article.get("headline") or "").strip() and str(article.get("url") or "").strip():
                articles.append(article)
        if articles:
            return articles
    raise ETLError(f"The alphaXiv home page carries no JSON-LD list of articles named {TRENDING_LIST_NAME!r}: its markup changed", etl_name=ETL_NAME, phase="extract")


def _text(value: Any) -> str:
    """A text of the page as one paragraph: entities decoded (an abstract keeps the ``&gt;`` of the arXiv page it came from)."""
    return " ".join(html.unescape(str(value or "")).split())


def paper_record(article: dict[str, Any], fetched_at: str) -> dict[str, Any]:
    """One trending article shaped like the papers of the ArXiv tab."""
    link = str(article.get("url") or "").strip()
    paper_id = link[len(ALPHAXIV_ABS_URL) :] if link.startswith(ALPHAXIV_ABS_URL) else ""
    arxiv_id = paper_id if _ARXIV_ID.fullmatch(paper_id) else ""
    return {
        "source": ETL_NAME,
        "source_category": "trending_research",
        "id": f"{ARXIV_ABS_URL}{arxiv_id}" if arxiv_id else link,
        "link": link,
        "arxiv_id": arxiv_id,
        "title": _text(article.get("headline")),
        "summary": _text(article.get("description"))[:800],
        "authors": _names(article.get("author")),
        "published": str(article.get("datePublished") or ""),
        "upvotes": _interaction(article.get("interactionStatistic"), "LikeAction"),
        "views": _interaction(article.get("interactionStatistic"), "ViewAction"),
        "fetched_at": fetched_at,
        "platform": "alphaxiv",
        "content_type": "research_paper",
        "language": "en",
        "region": "global",
    }


def save_trending_papers(records: list[dict[str, Any]]) -> str:
    """Persist the trending papers to ``data/arxiv/alphaxiv_trending_latest.json``; returns the path written."""
    output_dir = os.path.join(get_project_root(), "data", "arxiv")
    ensure_directories([output_dir])
    path = os.path.join(output_dir, OUTPUT_FILENAME)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2, ensure_ascii=False)
    logger.info(f"Saved {len(records)} alphaXiv trending papers to {path}")
    return path


def main() -> None:
    """Run the alphaXiv trending papers ETL: a page without the list fails the run and leaves the previous file."""
    logger.info(f"Starting alphaXiv trending papers ETL: {ALPHAXIV_HOME_URL}")
    articles = trending_articles(fetch_home_page())
    if len(articles) < MIN_TRENDING_PAPERS:
        raise ETLError(f"The alphaXiv trending list holds {len(articles)} articles, fewer than the {MIN_TRENDING_PAPERS} it is read by", etl_name=ETL_NAME, phase="extract")
    fetched_at = utc_now().isoformat()
    records = [paper_record(article, fetched_at) for article in articles]
    path = save_trending_papers(records)
    logger.info(f"alphaXiv trending papers ETL complete: {len(records)} papers ({sum(1 for r in records if r['arxiv_id'])} with an arXiv id) saved to {path}")


if __name__ == "__main__":
    main()
