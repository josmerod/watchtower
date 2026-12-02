"""The arXiv ETL and its classifier: building the ETL is not a request to NLTK's index (T-301).

``ArxivETL()`` builds an ``NLPContentClassifier``, which makes sure of the NLTK data it tokenizes with. The check
looked for paths NLTK never installs, so every construction of the ETL asked the index again, and asked for two
packages NLTK 3.10 no longer serves. In the image the data is baked in; here nothing reaches the network.
"""

import logging

import nltk
import pytest
import requests

import src.utils.file_system as file_system
from src.config.settings import get_settings
from src.utils import nlp_classifier
from src.utils.nlp_classifier import NLTK_RESOURCES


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
