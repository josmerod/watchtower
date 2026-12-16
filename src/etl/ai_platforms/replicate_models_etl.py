"""Replicate Models ETL

Fetches the trending models from the Replicate API. Requires `REPLICATE_API_TOKEN`: without it the module says so
once and ends with the exit code 0. With it, a run that reads nothing because the API refused, did not answer or
answered another shape ends with the exit code 1. An empty collection is the only empty answer. The Tech Radar reads
the file (T-407).
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime
from typing import Any

import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.ai_platforms.replicate_models_etl")


BASE_URL = "https://api.replicate.com/v1/collections/trending"
ENV_KEY = "REPLICATE_API_TOKEN"


class ReplicateError(RuntimeError):
    """The API refused, did not answer or answered another shape. The message is this module's own words: no key, no address."""


def fetch_replicate_trending() -> list[dict[str, Any]]:
    token = os.getenv(ENV_KEY)
    if not token:
        logger.info(f"{ENV_KEY} not set; skipping Replicate ETL.")
        return []
    headers = {"Authorization": f"Token {token}", "User-Agent": WATCHTOWER_USER_AGENT}
    try:
        resp = requests.get(BASE_URL, headers=headers, timeout=30)
    except requests.RequestException as e:
        # The exception quotes the request that failed, and the request carries the key: the type alone is said (T-397)
        raise ReplicateError(f"no answer ({type(e).__name__})") from None
    if resp.status_code != 200:
        # The body of a refusal can quote the key it refused: the status alone is said
        raise ReplicateError(f"the API answered {resp.status_code}")
    try:
        data = resp.json()
    except ValueError:
        raise ReplicateError("the answer is not JSON") from None
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        raise ReplicateError("the answer names no list of models")

    items: list[dict[str, Any]] = []
    for it in results:
        model = it.get("model") if isinstance(it, dict) else None
        if not isinstance(model, dict):
            continue
        name, owner, url = model.get("name", ""), model.get("owner", ""), model.get("url", "")
        tags = it.get("tags", [])
        items.append(
            {
                # Shaped as the Ollama records the Tech Radar reads (T-075): its column shows them since T-407
                "title": f"{owner}/{name}" if owner else name,
                "link": url,
                "summary": " · ".join(tag for tag in tags if isinstance(tag, str)) if isinstance(tags, list) else "",
                "name": name,
                "owner": owner,
                "url": url,
                "tags": tags,
                "platform": "replicate",
                "content_type": "model",
                "fetched_at": datetime.now(UTC).isoformat(),
            }
        )
    if results and not items:
        # A shape the module does not read is not an empty collection
        raise ReplicateError(f"{len(results)} results and not one names a model")
    logger.info(f"Fetched {len(items)} Replicate trending models")
    return items


def save_replicate(items: list[dict[str, Any]]) -> None:
    if not items:
        logger.info("No Replicate models to save")
        return
    output_dir = os.path.join(get_project_root(), "data", "ai_platforms")
    ensure_directories([output_dir])
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_file = os.path.join(output_dir, f"replicate_trending_{ts}.json")
    latest_file = os.path.join(output_dir, "replicate_trending_latest.json")
    write_json_whole(json_file, items)
    write_json_whole(latest_file, items)
    logger.info("Saved Replicate trending latest and timestamped outputs")


def main() -> None:
    logger.info("Starting Replicate Models ETL")
    try:
        items = fetch_replicate_trending()
    except ReplicateError as e:
        # Said with this module's own words, and a failed run: caught and turned into an empty list, it looked empty
        logger.error(f"Replicate models ETL failed: {e}")
        sys.exit(1)
    if items:
        save_replicate(items)
    logger.info(f"Replicate Models ETL complete: {len(items)} models")


if __name__ == "__main__":
    main()
