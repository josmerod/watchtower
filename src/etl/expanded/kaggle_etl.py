"""Kaggle datasets ETL, keyless (T-299).

Kaggle's API v1 answers its lists of public datasets without a key: ``GET https://www.kaggle.com/api/v1/datasets/list``,
20 datasets a page, ordered by ``sort_by`` (``hottest``, ``published``, ``votes``…). The list of competitions asks for
authentication, so none is read.

Until 2026-12-02 this ETL wrote two invented records every cycle («Sample Dataset», «Sample Competition») and the
public API served them as data.

Output (under ``data/kaggle/output/``):
- ``kaggle_latest.json`` — the datasets of the two listings, hottest first, each carrying ``metadata.listings``
  saying where it appeared; read by ``/api/v1/expanded`` (``EXPANDED_SOURCES_CONFIG``) and watched by the
  freshness watcher.
- ``kaggle_<timestamp>.json`` — the same, one copy per run.
- ``kaggle_metrics.json`` — the counters of the model.

A request that fails fails the run: the previous files stay, and the streak rule of ``BaseETL`` decides what an
empty answer means. Runnable standalone: ``uv run python -m src.etl.expanded.kaggle_etl``
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

import requests

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.base import BaseETL
from src.exceptions.base import error_frames, error_text
from src.exceptions.etl import ETLError
from src.models.kaggle import KaggleDatasetModel, KaggleMetricsModel
from src.utils.datetime_utils import utc_now
from src.utils.file_system import write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.expanded.kaggle_etl")

LIST_URL = "https://www.kaggle.com/api/v1/datasets/list"
# The listings read, ``sort_by`` and how many pages of each (20 datasets a page): the hottest, and the newest published.
LISTINGS: dict[str, int] = {"hottest": 2, "published": 3}
REQUEST_DELAY_SECONDS = 1.0
REQUEST_TIMEOUT_SECONDS = 30


def _count(value: Any) -> int:
    """A counter of the API as an int; anything else is 0."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _api_fields(item: dict[str, Any]) -> dict[str, Any]:
    """The fields of the API once, without the mirrors it sends next to each (``titleNullable``, ``hasTitle``…)."""
    return {key: value for key, value in item.items() if not key.startswith("has") and not key.endswith("Nullable")}


def dataset_record(item: dict[str, Any], listing: str) -> dict[str, Any]:
    """One dataset of a listing, shaped like ``KaggleDatasetModel``; ``metadata.listings`` starts with the one it came from."""
    tags = [tag for tag in item.get("tags") or [] if isinstance(tag, dict)]
    ref = str(item.get("ref") or "")
    return {
        "dataset_id": str(item.get("id") or ref),
        "title": item.get("title") or "",
        "subtitle": item.get("subtitle") or None,
        "url": item.get("url") or f"https://www.kaggle.com/datasets/{ref}",
        "description": item.get("description") or None,
        "creator_id": item.get("ownerRef") or None,
        "creator_name": item.get("ownerName") or item.get("creatorName") or None,
        "total_downloads": _count(item.get("downloadCount")),
        "total_votes": _count(item.get("voteCount")),
        "total_kernels": _count(item.get("kernelCount")),
        "total_views": _count(item.get("viewCount")),
        "size_bytes": _count(item.get("totalBytes")) or None,
        "file_count": len(item.get("files") or []),
        "usability_rating": item.get("usabilityRating"),
        "tags": [str(tag.get("name")) for tag in tags if tag.get("name")],
        "categories": [str(tag.get("fullPath")) for tag in tags if tag.get("fullPath")],
        "license_name": item.get("licenseName") or None,
        "api_created_at": None,  # the listing does not say when a dataset was created
        "last_updated": item.get("lastUpdated") or None,
        "original_id": ref,
        "metadata": {**_api_fields(item), "listings": [listing]},
    }


def _tally(groups: list[list[str]]) -> dict[str, int]:
    """How many datasets carry each category."""
    counts: dict[str, int] = {}
    for group in groups:
        for name in group:
            counts[name] = counts.get(name, 0) + 1
    return counts


class KaggleETL(BaseETL[dict[str, Any], KaggleDatasetModel]):
    """ETL for the public lists of Kaggle datasets, without a key."""

    def __init__(self, listings: dict[str, int] | None = None, **kwargs: Any) -> None:
        # The fuzzy deduplication of BaseETL merges titles that look alike: series of datasets would lose records.
        # A dataset is told apart by its ``ref``, and ``extract`` already joins the listings by it.
        super().__init__(name="kaggle", description="Kaggle datasets ETL (public lists, keyless)", enable_deduplication=False, **kwargs)
        self.listings = dict(listings or LISTINGS)
        self.api_metrics = KaggleMetricsModel()

    # --- HTTP ---

    def _session(self) -> requests.Session:
        """One session for the run, under the client's name."""
        session = requests.Session()
        session.headers.update({"User-Agent": SCRAPER_BRANDED_USER_AGENT, "Accept": "application/json"})
        return session

    def _get_page(self, session: requests.Session, sort_by: str, page: int) -> list[dict[str, Any]]:
        """One page of a listing; a failure raises, so the run fails instead of looking empty."""
        url = f"{LIST_URL}?sort_by={sort_by}&page={page}"
        try:
            response = session.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            # Built from this module's own words and from what ``error_text`` says of the request, and chained to nothing: with the request error beneath it, ``error_text`` keeps the class alone and the run says ``ETLError`` (T-410)
            raise ETLError(f"Kaggle datasets list ({sort_by}, page {page}) could not be read: {error_text(exc)}", etl_name=self.name, phase="extract") from None
        if not isinstance(payload, list):
            raise ETLError(f"Kaggle datasets list ({sort_by}, page {page}) answered {type(payload).__name__}, not a list", etl_name=self.name, phase="extract")
        return [item for item in payload if isinstance(item, dict)]

    def extract(self) -> list[dict[str, Any]]:
        """Read the listings, a second apart, and join them by dataset."""
        records: dict[str, dict[str, Any]] = {}
        session = self._session()
        for sort_by, pages in self.listings.items():
            for page in range(1, pages + 1):
                if records:
                    time.sleep(REQUEST_DELAY_SECONDS)  # between every two requests of the run
                items = self._get_page(session, sort_by, page)
                added = 0
                for item in items:
                    ref = str(item.get("ref") or "")
                    if not ref or not item.get("title"):
                        continue
                    if ref in records:  # a dataset of both listings keeps one record and names both
                        if sort_by not in records[ref]["metadata"]["listings"]:
                            records[ref]["metadata"]["listings"].append(sort_by)
                        continue
                    records[ref] = dataset_record(item, sort_by)
                    added += 1
                self.logger.info(f"Kaggle datasets, {sort_by} page {page}: {len(items)} read, {added} new")
                if added == 0 and page > 1:  # the listing repeats itself: there are no more pages
                    break
        self.logger.info(f"Kaggle: {len(records)} datasets from {', '.join(self.listings)}")
        return list(records.values())

    # --- Pipeline ---

    def transform(self, raw_data: list[dict[str, Any]]) -> list[KaggleDatasetModel]:
        """Validate the records into the model; an invalid one is counted and left out."""
        models: list[KaggleDatasetModel] = []
        for raw in raw_data:
            try:
                models.append(KaggleDatasetModel.model_validate(raw))
            except ValueError as exc:
                self.logger.warning(f"Skipped a dataset that does not validate: {exc}")
                self.metrics.records_failed += 1
        self.logger.info(f"Transformed {len(models)} datasets")
        return models

    def load(self, data: list[KaggleDatasetModel]) -> None:
        """Write the timestamped copy, the latest file and the metrics."""
        items_data = [item.model_dump(mode="json") for item in data]
        self.api_metrics.total_datasets_discovered = len(data)
        self.api_metrics.category_distribution = _tally([item["categories"] for item in items_data])
        self.api_metrics.total_downloads = sum(item["total_downloads"] for item in items_data)
        self.api_metrics.total_views = sum(item["total_views"] for item in items_data)

        timestamp = utc_now().strftime("%Y%m%d_%H%M%S")
        main_file = self.output_dir / f"kaggle_{timestamp}.json"
        latest_file = self.output_dir / "kaggle_latest.json"
        metrics_file = self.output_dir / "kaggle_metrics.json"

        write_json_whole(main_file, items_data)
        write_json_whole(latest_file, items_data)
        write_json_whole(metrics_file, self.api_metrics.model_dump(mode="json"))

        self.logger.info(f"Saved {len(data)} items")


def main() -> None:
    """Main entry point for the Kaggle ETL."""
    logger.info("Starting Kaggle ETL")

    try:
        etl = KaggleETL()
        metrics = etl.run()
        logger.info(f"ETL completed: {metrics.records_loaded} records loaded")
    except Exception as e:
        # The frames of the error instead of a traceback (``exc_info``): a traceback prints the message of every error of the
        # chain, and the one of a failed request repeats the address and its key (T-410).
        logger.error(f"ETL failed: {error_text(e)}\n{error_frames(e)}")
        raise


if __name__ == "__main__":
    main()
