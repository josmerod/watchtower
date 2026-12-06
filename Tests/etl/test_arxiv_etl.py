"""The arXiv ETL and its classifier: building the ETL is not a request to NLTK's index (T-301).

``ArxivETL()`` builds an ``NLPContentClassifier``, which makes sure of the NLTK data it tokenizes with. The check
looked for paths NLTK never installs, so every construction of the ETL asked the index again, and asked for two
packages NLTK 3.10 no longer serves. In the image the data is baked in; here nothing reaches the network.
"""

import json
import logging
from datetime import UTC, datetime

import nltk
import pytest
import requests

import src.etl.arxiv.arxiv_etl as arxiv_etl
import src.utils.file_system as file_system
from src.config.settings import get_settings
from src.utils import nlp_classifier
from src.utils.nlp_classifier import NLTK_RESOURCES
from Tests.etl.clocks import madrid_clock, utc_clock


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    """Everything the ETL, its watcher and its classifier write goes to a temporary project (BaseETL reads the settings),
    and no request leaves the process: the watcher's API is paced by its terms, and a unit test never calls it."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)
    monkeypatch.setattr(nlp_classifier, "_LOOKED_FOR", set())
    monkeypatch.setattr(requests.Session, "request", lambda *args, **kwargs: pytest.fail("a unit test reached the arXiv API"))
    return tmp_path


def _nltk(monkeypatch, *, has_data: bool) -> list[str]:
    """``nltk.data.find`` answers from the data or not at all; every download is recorded, and none reaches the index."""
    asked: list[str] = []
    found = {path for _, path in NLTK_RESOURCES}
    monkeypatch.setattr(nltk.data, "find", lambda path: path if has_data and path in found else (_ for _ in ()).throw(LookupError(path)))
    monkeypatch.setattr(nltk, "download", lambda name, quiet=False: asked.append(name) or True)
    return asked


def test_building_the_etl_asks_nltk_for_nothing_when_the_data_is_there(monkeypatch):
    """The image's case: the three packages are in place and the index is never mentioned."""
    asked = _nltk(monkeypatch, has_data=True)

    from src.etl.arxiv.arxiv_etl import ArxivETL

    etl = ArxivETL()
    assert etl.classifier.name == "arxiv_classifier" and etl.watcher.name == "arxiv"
    assert etl.logger.name == "ETL.arxiv"
    assert asked == []


def test_without_the_data_two_etls_cost_three_requests(monkeypatch):
    """One lookup per resource per process: the second ETL built in it asks nothing."""
    asked = _nltk(monkeypatch, has_data=False)

    from src.etl.arxiv.arxiv_etl import ArxivETL

    ArxivETL()
    ArxivETL(days_back=3, max_results=10)
    assert asked == [name for name, _ in NLTK_RESOURCES]


def test_a_skipped_check_of_the_watcher_leaves_extract_empty(monkeypatch, caplog):
    """The watcher skipping its check is not a fetch: no papers, and the ETL says so in its log."""
    _nltk(monkeypatch, has_data=True)

    from src.etl.arxiv.arxiv_etl import ArxivETL

    etl = ArxivETL()
    runs: list[dict] = []
    monkeypatch.setattr(etl.watcher, "run", lambda **kwargs: runs.append(kwargs))  # never the arXiv API from a unit test
    monkeypatch.setattr(etl.watcher, "last_check_skipped", "paced: the last request was a second ago")
    with caplog.at_level(logging.ERROR, logger="ETL.arxiv"):
        assert etl.extract() == []
    assert runs == [{"continuous": False, "max_runs": 1}]
    assert "The watcher skipped its check (paced: the last request was a second ago)" in caplog.text
    assert etl.transform([]) == []


def _paper(paper_id: str, repository: str | None) -> dict:
    """A paper as the watcher writes it, with the repository its summary links to."""
    return {"id": paper_id, "title": "A paper", "summary": f"The code is at {repository}." if repository else "No code", "categories": ["cs.LG"]}


def _transform(monkeypatch, etl, papers: list[dict], github_results: dict) -> list[dict]:
    """``transform`` with the classifier and the repository lookups replaced: no model is trained and no request leaves."""
    classification = {"cluster_id": 1, "cluster_label": "cs.LG", "cluster_keywords": ["learning"], "document_keywords": ["learning"]}
    monkeypatch.setattr(etl.classifier, "train_classifier", lambda *args, **kwargs: None)
    monkeypatch.setattr(etl.classifier, "save_model", lambda *args, **kwargs: None)
    monkeypatch.setattr(etl.classifier, "batch_classify", lambda texts: [classification for _ in texts])
    monkeypatch.setattr(arxiv_etl, "get_github_repo_info_batch", lambda urls, github_token=None: github_results)
    return etl.transform(papers)


def test_a_paper_whose_lookup_got_nothing_keeps_the_previous_run_values(monkeypatch, caplog):
    """The keyless quota is spent on many a cycle (T-344): a paper keeps the figures the previous run found for the same
    repository, a revised paper included, instead of showing nothing until a run that gets through."""
    _nltk(monkeypatch, has_data=True)

    from src.etl.arxiv.arxiv_etl import ArxivETL

    etl = ArxivETL()
    earlier = {"id": "2401.12345v1", "github_html_url": "https://github.com/Owner/Repo", "github_stars": 12, "github_language": "Python"}
    (etl.data_dir / "arxiv_papers_latest.json").write_text(json.dumps([earlier]), encoding="utf-8")

    with caplog.at_level(logging.INFO, logger="ETL.arxiv"):
        [revised] = _transform(monkeypatch, etl, [_paper("2401.12345v2", "https://github.com/owner/repo")], {})

    assert revised["github_stars"] == 12 and revised["github_html_url"] == "https://github.com/Owner/Repo" and revised["github_language"] == "Python"
    assert "1 papers; they keep the values of the previous run" in caplog.text
    assert "Failed to fetch GitHub info" not in caplog.text


def test_another_repository_or_an_unknown_paper_gets_nothing(monkeypatch, caplog):
    """The previous values follow the repository, not just the paper: another repository in a new version, or a paper that
    was not there before, is left empty and said so as before."""
    _nltk(monkeypatch, has_data=True)

    from src.etl.arxiv.arxiv_etl import ArxivETL

    etl = ArxivETL()
    earlier = {"id": "2401.12345v1", "github_html_url": "https://github.com/Owner/Repo", "github_stars": 12}
    (etl.data_dir / "arxiv_papers_latest.json").write_text(json.dumps([earlier]), encoding="utf-8")
    papers = [_paper("2401.12345v2", "https://github.com/another/repo"), _paper("2403.00001v1", "https://github.com/owner/repo")]

    with caplog.at_level(logging.INFO, logger="ETL.arxiv"):
        first, second = _transform(monkeypatch, etl, papers, {})

    assert first["github_stars"] is None and second["github_stars"] is None
    assert caplog.text.count("Failed to fetch GitHub info") == 2
    assert "they keep the values of the previous run" not in caplog.text


def test_a_lookup_that_got_something_wins_over_the_previous_run(monkeypatch):
    """Fresh figures are never traded for old ones."""
    _nltk(monkeypatch, has_data=True)

    from src.etl.arxiv.arxiv_etl import ArxivETL

    etl = ArxivETL()
    earlier = {"id": "2401.12345v1", "github_html_url": "https://github.com/Owner/Repo", "github_stars": 12}
    (etl.data_dir / "arxiv_papers_latest.json").write_text(json.dumps([earlier]), encoding="utf-8")
    fresh = {"github_html_url": "https://github.com/Owner/Repo", "github_stars": 20}

    [paper] = _transform(monkeypatch, etl, [_paper("2401.12345v2", "https://github.com/owner/repo")], {"https://github.com/owner/repo": fresh})

    assert paper["github_stars"] == 20


def test_without_a_previous_file_a_failed_lookup_is_a_warning(monkeypatch, caplog):
    """The first run, or an unreadable previous file: the fields are empty and the log says so, as before."""
    _nltk(monkeypatch, has_data=True)

    from src.etl.arxiv.arxiv_etl import ArxivETL

    etl = ArxivETL()
    (etl.data_dir / "arxiv_papers_latest.json").write_text("{not json", encoding="utf-8")

    with caplog.at_level(logging.INFO, logger="ETL.arxiv"):
        [paper] = _transform(monkeypatch, etl, [_paper("2401.12345v1", "https://github.com/owner/repo")], {})

    assert paper["github_stars"] is None and paper["github_html_url"] is None
    assert caplog.text.count("Failed to fetch GitHub info for https://github.com/owner/repo") == 1
    assert "they keep the values of the previous run" not in caplog.text


# --- The stamps the ETL writes name their zone (T-390, outside ``news``) ---

AFTER = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize("clock", [madrid_clock(AFTER), utc_clock(AFTER)], ids=["a machine in Madrid", "a machine in UTC"])
def test_the_stamp_of_the_cluster_statistics_names_its_zone_whatever_the_clock_of_the_machine(tmp_path, monkeypatch, clock):
    """``generated_at`` of ``cluster_statistics.json`` is an aware instant in UTC.

    It was the wall clock of the machine without a zone: in the container the hour of Madrid, written as if it were UTC.
    """
    from src.etl.arxiv.arxiv_etl import ArxivETL

    etl = ArxivETL.__new__(ArxivETL)  # only what the statistics read: where they go, and the logger
    etl.output_dir = tmp_path / "data" / "arxiv" / "output"
    etl.logger = logging.getLogger("test.arxiv_etl")
    monkeypatch.setattr(arxiv_etl, "datetime", clock)

    etl._generate_cluster_statistics([{"id": "2401.00001v1", "cluster_id": 1, "cluster_label": "cs.LG"}])

    statistics = json.loads((etl.output_dir.parent / "processed" / "cluster_statistics.json").read_text(encoding="utf-8"))
    assert statistics["generated_at"] == "2026-12-06T12:00:00+00:00"
