"""alphaXiv hot papers ETL — keyed (T-356).

The «Hot» feed of the last 30 days of alphaXiv (https://www.alphaxiv.org/), the keyed companion of the trending ETL:
the keyless home page's JSON-LD keeps carrying titles and abstracts, and the keyed API adds the app's own feed in the
order of the app. The endpoint is the one alphaXiv's own MCP docs describe (https://www.alphaxiv.org/docs/mcp), and
row T-356 names: the server at ``https://api.alphaxiv.org/mcp/v1`` takes one JSON-RPC ``tools/call`` of
``get_hot_feed`` with ``Authorization: Bearer <key>`` and answers 1-200 stable identifiers (``universal_paper_id``)
in feed order, no pagination; an empty feed answers ``{"papers": []}``, and reading the feed makes no model calls and
consumes no assistant quota. The feed names identifiers only, so title, authors and the rest stay with the trending
ETL; a record here links each identifier to the paper's pages (alphaXiv's own, and arXiv's when it is one).

Needs ``ALPHAXIV_API_KEY``: without it the module says so once, writes nothing and ends with the exit code 0. With
it, a success with no papers fails the run (a feed that holds nothing is a feed read wrong) and the previous file
stays; a refused or unanswered request propagates and fails it the same way.

Usage:
    uv run python -m src.etl.arxiv.alphaxiv_hot_etl

Output:
    data/arxiv/alphaxiv_hot_latest.json, next to the trending one, plus a dated copy per run under data/alphaxiv_hot/output/.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.base import BaseETL
from src.exceptions.etl import ETLError
from src.utils.datetime_utils import utc_now, utc_stamp
from src.utils.file_system import write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.arxiv.alphaxiv_hot_etl")

ETL_NAME = "alphaxiv_hot"
ENV_KEY = "ALPHAXIV_API_KEY"
# The server of alphaXiv's own MCP docs and of row T-356: JSON-RPC over streamable HTTP, without sessions.
MCP_URL = "https://api.alphaxiv.org/mcp/v1"
HOT_FEED_TOOL = "get_hot_feed"
# The docs cap the feed at 200 entries (1-200, default 20): a run takes the whole feed it is allowed.
FEED_LIMIT = 200
REQUEST_TIMEOUT_SECONDS = 30
ALPHAXIV_ABS_URL = "https://www.alphaxiv.org/abs/"
ARXIV_ABS_URL = "https://arxiv.org/abs/"
_ARXIV_ID = re.compile(r"\d{4}\.\d{4,5}(v\d+)?")
OUTPUT_FILENAME = "alphaxiv_hot_latest.json"


def json_rpc_answer(response: requests.Response) -> dict[str, Any]:
    """The JSON-RPC answer object of a response: a JSON body, or the data line of a streamable-HTTP body.

    The server answers ``application/json`` or streams ``text/event-stream``; an event carries one data line, and the
    last one is the answer. A body that is neither fails with the module's own words: the request carried the key in
    its header, and no message of the module quotes a body or an address (the form of T-397).
    """
    if "text/event-stream" in response.headers.get("Content-Type", ""):
        for line in reversed(response.text.splitlines()):
            if line.startswith("data:"):
                try:
                    answer = json.loads(line[len("data:") :].strip())
                except ValueError:
                    break
                return answer if isinstance(answer, dict) else {}
        raise ETLError("the answer of the hot feed is not JSON", etl_name=ETL_NAME, phase="extract")
    try:
        answer = response.json()
    except ValueError:
        raise ETLError("the answer of the hot feed is not JSON", etl_name=ETL_NAME, phase="extract") from None
    return answer if isinstance(answer, dict) else {}


def feed_papers(answer: dict[str, Any]) -> list[dict[str, Any]]:
    """The entries of the feed of a JSON-RPC answer, in the order the feed gave them.

    The payload of the tool is read from ``structuredContent`` when the server names it, and from the text of the
    answer's content otherwise; both carry ``{"papers": [...]}`` with one identifier a paper. An answer that carries
    an error of the API, no result, or no list of papers is an answer the module does not read: it fails the run
    rather than passing for an empty feed.
    """
    if "error" in answer:
        code = answer["error"].get("code") if isinstance(answer["error"], dict) else None
        raise ETLError(f"the API answered error {code}", etl_name=ETL_NAME, phase="extract")
    result = answer.get("result")
    if not isinstance(result, dict):
        raise ETLError("the answer names no result", etl_name=ETL_NAME, phase="extract")
    payload = result.get("structuredContent")
    if not isinstance(payload, dict):
        payload = None
        for content in result.get("content") or []:
            if isinstance(content, dict) and content.get("type") == "text":
                try:
                    payload = json.loads(str(content.get("text") or ""))
                except ValueError:
                    raise ETLError("the answer of the hot feed is not JSON", etl_name=ETL_NAME, phase="extract") from None
                break
    papers = payload.get("papers") if isinstance(payload, dict) else None
    if not isinstance(papers, list):
        raise ETLError("the answer names no list of papers", etl_name=ETL_NAME, phase="extract")
    return [paper for paper in papers if isinstance(paper, dict) and str(paper.get("universal_paper_id") or "").strip()]


def fetch_hot_feed(api_key: str) -> list[dict[str, Any]]:
    """Read the hot feed once: one POST, the key in its header, and the papers in the order of the feed.

    A failed request raises ``requests.RequestException`` (a refusal through ``raise_for_status``): it propagates,
    and the stage that asked fails the run — never caught here into an empty list.
    """
    response = requests.post(
        MCP_URL,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": WATCHTOWER_USER_AGENT},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": HOT_FEED_TOOL, "arguments": {"limit": FEED_LIMIT}}},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    papers = feed_papers(json_rpc_answer(response))
    logger.info(f"Read {len(papers)} papers of the {HOT_FEED_TOOL} feed")
    return papers


def paper_record(entry: dict[str, Any], fetched_at: str) -> dict[str, Any]:
    """One hot paper shaped like the records of the trending ETL, so the readers of the ArXiv tab read both alike.

    The feed gives identifiers only: the fields it does not name stay empty, and a record links the identifier to
    alphaXiv's own page of it and to arXiv's when it carries an arXiv id.
    """
    paper_id = str(entry.get("universal_paper_id") or "").strip()
    arxiv_id = paper_id if _ARXIV_ID.fullmatch(paper_id) else ""
    link = f"{ALPHAXIV_ABS_URL}{paper_id}"
    authors = entry.get("authors")
    return {
        "source": ETL_NAME,
        "source_category": "trending_research",
        "id": f"{ARXIV_ABS_URL}{arxiv_id}" if arxiv_id else link,
        "link": link,
        "arxiv_id": arxiv_id,
        "title": str(entry.get("title") or ""),
        "summary": str(entry.get("abstract") or "")[:800],
        "authors": [str(name) for name in authors] if isinstance(authors, list) else [],
        "published": str(entry.get("publication_date") or ""),
        "upvotes": 0,
        "views": 0,
        "fetched_at": fetched_at,
        "platform": "alphaxiv",
        "content_type": "research_paper",
        "language": "en",
        "region": "global",
    }


class AlphaxivHotETL(BaseETL[dict[str, Any], dict[str, Any]]):
    """The keyed «Hot» feed of 30 days: one request a run, the records of the trending ETL, the latest file beside it."""

    def __init__(self, api_key: str | None = None, **kwargs: Any):
        super().__init__(name=ETL_NAME, description="alphaXiv hot papers of the last 30 days over its keyed MCP API", **kwargs)
        self.api_key = api_key if api_key is not None else os.getenv(ENV_KEY)

    def extract(self) -> list[dict[str, Any]]:
        """Fetch the feed's entries; a run without the key or a success without papers fails here."""
        if not self.api_key:
            raise ETLError(f"{ENV_KEY} is not set: the hot feed is a keyed source", etl_name=ETL_NAME, phase="extract")
        papers = fetch_hot_feed(self.api_key)
        if not papers:
            raise ETLError("The alphaXiv hot feed answered with no papers: the API said success and the feed holds nothing", etl_name=ETL_NAME, phase="extract")
        return papers

    def transform(self, data: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Normalize the feed's entries into the record shape of the trending ETL, one clock for the whole run."""
        fetched_at = utc_stamp(utc_now())
        return [paper_record(entry, fetched_at) for entry in data]

    def load(self, data: list[dict[str, Any]]) -> None:
        """Persist the records: the latest file where the watcher reads it, a dated copy beside the run summary."""
        arxiv_dir = self.data_dir.parent / "arxiv"
        arxiv_dir.mkdir(parents=True, exist_ok=True)
        latest = arxiv_dir / OUTPUT_FILENAME
        write_json_whole(latest, data)
        dated = self.output_dir / f"{ETL_NAME}_{utc_now():%Y%m%d_%H%M%S}.json"
        write_json_whole(dated, data)
        self.logger.info(f"Saved {len(data)} alphaXiv hot papers to {latest} ({dated.name} beside the run summary)")


def main() -> None:
    """Run the hot papers ETL: without the key one line is said, nothing is written and the exit code stays 0."""
    api_key = os.getenv(ENV_KEY)
    if not api_key:
        logger.info(f"{ENV_KEY} not set; skipping alphaXiv hot ETL.")
        return
    logger.info(f"Starting alphaXiv hot papers ETL: {HOT_FEED_TOOL} over {MCP_URL}")
    AlphaxivHotETL(api_key=api_key).run()


if __name__ == "__main__":
    main()
