"""ETL module for fetching, processing, and classifying research papers from ArXiv."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

# Optional import; not required for basic latest files generation
try:
    from paperswithcode import PapersWithCodeClient  # type: ignore
except Exception:
    PapersWithCodeClient = None

from src.etl.base import BaseETL
from src.exceptions.base import error_text
from src.utils.file_system import write_json_whole
from src.utils.github_utils import find_github_links_in_text, get_github_repo_info, get_github_repo_info_batch
from src.utils.nlp_classifier import NLPContentClassifier
from src.watchers.arxiv_watcher import ArxivWatcher

# The fields a repository lookup fills
_GITHUB_FIELDS = (
    "github_html_url",
    "github_description",
    "github_stars",
    "github_forks",
    "github_watchers",
    "github_open_issues",
    "github_last_updated",
    "github_created_at",
    "github_language",
    "github_languages",
    "github_topics",
    "github_has_issues",
    "github_has_projects",
    "github_has_wiki",
    "github_has_pages",
    "github_default_branch",
)


def _paper_key(paper_id: Any) -> str:
    """A paper's id without its version (``2401.12345v2`` becomes ``2401.12345``): a revised paper keeps its repository."""
    return re.sub(r"v\d+$", "", str(paper_id))


# What a run keeps of the GitHub fields of the previous papers when their file could not be read (T-496)
NOT_KEPT = "none are kept in this run; the first run the keyless quota lets through reads them again"


def _previous_github_info(path: Path, logger: logging.Logger) -> dict[str, dict[str, Any]]:
    """The GitHub fields of the papers of a previous ``arxiv_papers_latest.json``, by paper id without its version.

    Only the papers that hold a repository are kept. A file that is missing gives an empty mapping: the first run.

    A file that is there and cannot be read whole gives an empty mapping too, with one line at WARNING (T-496). This is
    a cache, not a record: the fields are asked again whenever the keyless quota lets a lookup through (T-344), and a
    run that failed here would take every paper of the tab stale for an enrichment. Until 2026-12-09 such a file said
    nothing.
    """
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:  # not text, or cannot be opened
        logger.warning(f"The GitHub fields of the previous papers could not be read ({error_text(exc)}): {NOT_KEPT}")
        return {}
    if not isinstance(previous, list):
        logger.warning(f"The previous papers file holds no list of papers: {NOT_KEPT}")
        return {}
    kept: dict[str, dict[str, Any]] = {}
    for paper in previous:
        if isinstance(paper, dict) and paper.get("github_html_url"):
            kept.setdefault(_paper_key(paper.get("id")), {field: paper.get(field) for field in _GITHUB_FIELDS})
    return kept


def _papers_as_csv(csv_file: Path, papers: list[dict[str, Any]]) -> None:
    """Write the papers as CSV: a list is joined, and the languages of a repository become ``key:value`` pairs, as the file always read."""
    df = pd.DataFrame(papers)
    for col in ("authors", "categories", "cluster_keywords", "extracted_keywords", "github_topics"):
        if col in df.columns:
            df[col] = df[col].apply(lambda x: ", ".join(map(str, x)) if isinstance(x, list) else x)
    if "github_languages" in df.columns:
        df["github_languages"] = df["github_languages"].apply(lambda x: ", ".join([f"{k}:{v}" for k, v in x.items()]) if isinstance(x, dict) else x)
    df.to_csv(csv_file, index=False, encoding="utf-8")


class ArxivETL(BaseETL[dict[str, Any], dict[str, Any]]):
    """ETL process for ArXiv papers using BaseETL framework.

    This ETL:
    1. Collects papers from ArXiv using the ArxivWatcher
    2. Processes and classifies the papers using NLP
    3. Transforms the data into structured formats
    4. Loads the processed data for use by other systems
    """

    def __init__(
        self,
        days_back: int = 7,
        max_results: int = 100,
        n_clusters: int = 10,
        **kwargs,
    ):
        """Initialize the ArXiv ETL.

        Args:
            days_back: Number of days back to collect papers
            max_results: Maximum number of papers to retrieve
            n_clusters: Number of clusters for the classifier
            **kwargs: Additional arguments for BaseETL
        """
        super().__init__(
            name="arxiv",
            description="ArXiv research papers ETL with NLP classification",
            **kwargs,
        )

        # Initialize watcher
        self.watcher = ArxivWatcher(
            name="arxiv",
            days_back=days_back,
            max_results=max_results,
            check_interval=86400,  # Run daily
        )

        # Initialize classifier
        self.classifier = NLPContentClassifier(name="arxiv_classifier")
        self.n_clusters = n_clusters

        self.logger.info(f"ArxivETL initialized with {days_back} days back, {max_results} max results")

    def extract(self) -> list[dict[str, Any]]:
        """Extract papers from ArXiv.

        Returns:
            List of papers with metadata
        """
        self.logger.info("Starting extraction phase")

        # Run the watcher once to collect papers
        self.watcher.run(continuous=False, max_runs=1)

        # A skipped check leaves the previous papers in the file. They are not this run's fetch,
        # so the run ends without records and the rule of BaseETL decides what that means.
        if self.watcher.last_check_skipped:
            self.logger.error(f"The watcher skipped its check ({self.watcher.last_check_skipped}); no papers from it")
            return []

        # Load papers from watcher output
        papers_file = self.watcher.data_dir / "latest_papers.json"
        self.logger.info(f"Attempting to load papers from: {papers_file}")

        if not papers_file.exists():
            self.logger.warning(f"File not found: {papers_file}. No papers found from watcher.")
            # List directory contents for debugging
            try:
                dir_contents = list(self.watcher.data_dir.iterdir())
                self.logger.info(f"Contents of {self.watcher.data_dir}: {dir_contents}")
            except Exception as e_ls:
                self.logger.error(f"Could not list directory {self.watcher.data_dir}: {e_ls}")
            return []

        try:
            papers = json.loads(papers_file.read_text(encoding="utf-8"))
            self.logger.info(f"Loaded {len(papers)} papers from watcher")
            return papers
        except Exception as e:
            self.logger.error(f"Error loading papers: {e!s}")
            return []

    def transform(self, papers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Transform and enrich papers with NLP classification and GitHub repository info.

        Args:
            papers: Raw papers from extraction phase

        Returns:
            Transformed papers with classification and GitHub info
        """
        if not papers:
            self.logger.warning("No papers to transform")
            return []

        self.logger.info(f"Starting transformation of {len(papers)} papers")

        # Extract text from papers for classification
        texts_for_classification = [f"{paper.get('title', '')} {paper.get('summary', '')}" for paper in papers]

        # Train or load classifier
        models_dir = Path(self.classifier.models_dir)
        model_path = models_dir / "model.pkl"
        if not model_path.exists():
            self.logger.info("Training new classifier")
            self.classifier.train_classifier(texts_for_classification, n_clusters=self.n_clusters)
            self.classifier.save_model()
        else:
            if not self.classifier.load_model():
                self.logger.info("Training new classifier (failed to load existing)")
                self.classifier.train_classifier(texts_for_classification, n_clusters=self.n_clusters)
                self.classifier.save_model()

        # Classify all papers
        classifications = self.classifier.batch_classify(texts_for_classification)

        # Merge classifications and GitHub info with papers
        # --- Pre-collect all GitHub URLs for concurrent fetching ---
        github_token = None  # Configure via environment if needed
        per_paper_github_urls: list[list[str]] = []
        all_github_urls: list[str] = []

        for paper in papers:
            text_to_search_github = f"{paper.get('summary', '')} {paper.get('comment', '')}"
            urls = find_github_links_in_text(text_to_search_github)
            per_paper_github_urls.append(urls)
            all_github_urls.extend(urls)

        # Single concurrent batch fetch — replaces N sequential get_github_repo_info() calls
        if all_github_urls:
            self.logger.info(f"Batch-fetching GitHub info for {len(all_github_urls)} URLs across {len(papers)} papers")
            github_results = get_github_repo_info_batch(all_github_urls, github_token=github_token)
        else:
            github_results = {}

        # --- Merge results into transformed papers ---
        transformed_papers = []
        github_url_idx = 0  # Tracks position in the flat all_github_urls list
        previous_github: dict[str, dict[str, Any]] | None = None  # The previous run's values, read when a lookup gave nothing
        kept_count = 0

        for i, paper in enumerate(papers):
            classification = classifications[i]

            # Initialize GitHub fields with defaults
            github_info: dict[str, Any] = dict.fromkeys(_GITHUB_FIELDS)

            # Apply the pre-fetched result for this paper's first GitHub URL
            urls = per_paper_github_urls[i]
            if urls:
                # Only fetch info for the first URL (same behavior as before)
                repo_info = github_results.get(all_github_urls[github_url_idx])
                if repo_info:
                    github_info.update(repo_info)
                else:
                    # The quota of the keyless API is spent on many a cycle (T-344): the paper keeps what the
                    # previous run found for the same repository instead of showing nothing until a good run
                    if previous_github is None:
                        previous_github = _previous_github_info(self.data_dir / "arxiv_papers_latest.json", self.logger)
                    earlier = previous_github.get(_paper_key(paper.get("id")))
                    if earlier and str(earlier["github_html_url"]).lower() == urls[0].lower():
                        github_info.update(earlier)
                        kept_count += 1
                    else:
                        # The paper is named, never the address of its repository: an address may carry a credential (T-410)
                        self.logger.warning(f"Failed to fetch GitHub info for paper {paper.get('id')}")
                github_url_idx += 1

            # Create transformed paper with classification and GitHub data
            transformed_paper = {
                **paper,
                "cluster_id": classification["cluster_id"],
                "cluster_label": classification["cluster_label"],
                "cluster_keywords": classification["cluster_keywords"],
                "extracted_keywords": classification["document_keywords"],
                **github_info,
                "processed_date": datetime.now(UTC).isoformat(),
            }

            transformed_papers.append(transformed_paper)

        if kept_count:
            self.logger.info(f"GitHub info was not fetched for {kept_count} papers; they keep the values of the previous run")

        self.logger.info(f"Transformed {len(transformed_papers)} papers into {len({c['cluster_id'] for c in classifications})} clusters")
        return transformed_papers

    def load(self, transformed_papers: list[dict[str, Any]]) -> None:
        """Load the transformed papers into various formats.

        The files the dashboard reads come first: ``arxiv_papers_latest.json`` and one file per category, the eleven the
        tabs and the freshness watcher read. A write that fails propagates, and ``run()`` fails the run with it. Until
        2026-12-06 the three blocks of this method logged their error and went on, so the cycle printed SUCCESS over files
        that grew old. The archive under ``output/`` comes next, which no reader opens: the same papers dated and as CSV,
        with their ``latest`` twins. A file of it that cannot be written is a warning, said with the type alone, and the
        run goes on.

        Args:
            transformed_papers: Transformed papers with classification and GitHub info
        """
        if not transformed_papers:
            self.logger.warning("No papers to load")
            return

        self.logger.info(f"Loading {len(transformed_papers)} transformed papers")

        # The files the dashboard reads: all the papers, then one per category
        write_json_whole(self.data_dir / "arxiv_papers_latest.json", transformed_papers)

        def by_cat(prefix: str):
            return [p for p in transformed_papers if any(prefix in c for c in p.get("categories", []))]

        splits = {
            "arxiv_machine_learning_latest.json": by_cat("cs.LG") + by_cat("stat.ML"),
            "arxiv_computer_vision_latest.json": by_cat("cs.CV"),
            "arxiv_natural_language_latest.json": by_cat("cs.CL"),
            "arxiv_neural_networks_latest.json": by_cat("cs.NE"),
            "arxiv_robotics_latest.json": by_cat("cs.RO"),
            "arxiv_reinforcement_learning_latest.json": by_cat("cs.AI"),
            # Added high-value research areas aligned with Watchtower's mission
            "arxiv_security_latest.json": by_cat("cs.CR") + by_cat("cs.CY"),
            "arxiv_systems_cloud_latest.json": by_cat("cs.DC") + by_cat("cs.AR") + by_cat("cs.OS"),
            "arxiv_quantum_latest.json": by_cat("quant-ph"),
            "arxiv_data_engineering_latest.json": by_cat("cs.DB") + by_cat("cs.DS") + by_cat("cs.IR"),
        }
        for filename, items in splits.items():
            write_json_whole(self.data_dir / filename, items)
        self.logger.info("Updated latest ArXiv dashboard files")

        # The archive under output/: no reader opens it
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        json_dir = self.output_dir / "json"
        csv_dir = self.output_dir / "csv"
        json_dir.mkdir(parents=True, exist_ok=True)
        csv_dir.mkdir(parents=True, exist_ok=True)
        self._archive(json_dir / f"papers_{timestamp}.json", write_json_whole, transformed_papers)
        self._archive(json_dir / "latest_papers.json", write_json_whole, transformed_papers)
        self._archive(csv_dir / f"papers_{timestamp}.csv", _papers_as_csv, transformed_papers)
        self._archive(csv_dir / "latest_papers.csv", _papers_as_csv, transformed_papers)

        # Generate cluster statistics
        self._generate_cluster_statistics(transformed_papers)

    def _archive(self, path: Path, write: Callable[..., Any], *args: Any) -> None:
        """Write one file no reader opens: a write that fails is said with the type alone, and the run goes on."""
        try:
            write(path, *args)
        except Exception as e:
            self.logger.warning(f"The archive {path.name} was not written ({type(e).__name__})")

    def _generate_cluster_statistics(self, papers: list[dict[str, Any]]):
        """Generate statistics about the paper clusters.

        Args:
            papers: Transformed papers with cluster information
        """
        if not papers:
            return

        # Count papers per cluster
        cluster_counts: dict[int, int] = {}
        for paper in papers:
            cluster_id = paper.get("cluster_id")
            if cluster_id is not None:
                # Ensure cluster_id is an integer for dictionary key
                try:
                    cluster_id = int(cluster_id)
                except (ValueError, TypeError):
                    self.logger.warning(f"Invalid cluster_id {cluster_id}, skipping")
                    continue
                cluster_counts[cluster_id] = cluster_counts.get(cluster_id, 0) + 1

        # Get cluster labels
        cluster_labels = {}
        for paper in papers:
            cluster_id = paper.get("cluster_id")
            if cluster_id is not None:
                try:
                    cluster_id = int(cluster_id)
                except (ValueError, TypeError):
                    continue
                if cluster_id not in cluster_labels:
                    cluster_labels[cluster_id] = paper.get("cluster_label", f"Cluster {cluster_id}")

        # Create statistics with type safety
        total_papers = len(papers)
        statistics = {
            "total_papers": total_papers,
            "total_clusters": len(cluster_counts),
            "clusters": [
                {
                    "id": cluster_id,
                    "label": cluster_labels.get(cluster_id, f"Cluster {cluster_id}"),
                    "paper_count": count,
                    "percentage": (round(count / total_papers * 100, 2) if total_papers > 0 else 0.0),
                }
                for cluster_id, count in sorted(cluster_counts.items(), key=lambda x: x[1], reverse=True)
            ],
            "generated_at": datetime.now(UTC).isoformat(),
        }

        # Save statistics: no reader opens the file
        processed_dir = self.output_dir.parent / "processed"
        processed_dir.mkdir(parents=True, exist_ok=True)
        self._archive(processed_dir / "cluster_statistics.json", write_json_whole, statistics)


if __name__ == "__main__":
    # Run the ETL pipeline
    etl = ArxivETL(days_back=7, max_results=100, n_clusters=8)
    etl.run()
