"""The NLTK data of the text classifier: what it asks for, how often, and what the image bakes in (T-301).

``NLPContentClassifier`` tokenizes with NLTK, and needs three data packages for it. Until T-301 its check looked
for paths that never matched what NLTK installs, so every construction asked the index again (one request per
``ArxivETL()``), and two of the names it asked for are packages NLTK 3.10 no longer serves.
"""

import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import nltk
import pytest

import src.utils.file_system as file_system
from src.utils import nlp_classifier
from src.utils.nlp_classifier import NLTK_RESOURCES, NLPContentClassifier

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = REPO_ROOT / "deployment" / "Dockerfile"
LEGACY = {"punkt", "averaged_perceptron_tagger", "wordnet"}


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A classifier built under a temporary project root; a download nobody stubbed is a failure, never a request."""
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)
    monkeypatch.setattr(nlp_classifier, "_LOOKED_FOR", set())
    monkeypatch.setattr(nltk, "download", lambda *args, **kwargs: pytest.fail("the test reached NLTK's index"))
    return tmp_path


def _no_data(monkeypatch, *, served=True, broken=False):
    """NLTK finds nothing, and its downloader records every request: ``served`` is what each one returns."""
    asked = []
    monkeypatch.setattr(nltk.data, "find", lambda path: (_ for _ in ()).throw(LookupError(path)))

    def download(name, quiet=False):
        asked.append(name)
        if broken:
            raise OSError("index unreachable")
        return served

    monkeypatch.setattr(nltk, "download", download)
    return asked


def test_the_resources_are_the_ones_nltk_310_serves():
    """Three packages by their current names, each at the path ``nltk.data.find`` answers for."""
    assert [name for name, _ in NLTK_RESOURCES] == ["stopwords", "punkt_tab", "averaged_perceptron_tagger_eng"]
    assert not LEGACY & {name for name, _ in NLTK_RESOURCES}
    assert [path for _, path in NLTK_RESOURCES] == ["corpora/stopwords", "tokenizers/punkt_tab", "taggers/averaged_perceptron_tagger_eng"]
    for _, path in NLTK_RESOURCES:  # the path NLTK's own reader would look up
        assert path.rsplit("/", 1)[-1] in {"stopwords", "punkt_tab", "averaged_perceptron_tagger_eng"}


def test_the_image_bakes_exactly_those_resources():
    """The Dockerfile step downloads the same names: a resource added to one list and not the other fails here."""
    step = next(line for line in DOCKERFILE.read_text(encoding="utf-8").splitlines() if "nltk.download" in line)
    baked = re.findall(r"'([a-z_]+)'", step)
    assert baked == [name for name, _ in NLTK_RESOURCES]
    assert "NLTK_DATA=" in DOCKERFILE.read_text(encoding="utf-8")  # and NLTK is told where to look


def _bake_step(tmp_path: Path, served: dict[str, bool]) -> tuple[int, str]:
    """Run the Dockerfile step's Python against an NLTK that answers ``served``: its exit code and its stderr."""
    step = next(line for line in DOCKERFILE.read_text(encoding="utf-8").splitlines() if "nltk.download" in line)
    payload = re.search(r'python -c "(.*)"$', step).group(1)
    (tmp_path / "nltk.py").write_text(f"def download(name, quiet=False):\n    return {served!r}.get(name, False)\n", encoding="utf-8")
    done = subprocess.run([sys.executable, "-c", payload], env={**os.environ, "PYTHONPATH": str(tmp_path)}, capture_output=True, text=True)
    return done.returncode, done.stderr


def test_the_bake_step_passes_when_the_index_served_everything(tmp_path):
    """Exit code zero with the three resources served: the step raised on 2026-12-02 with nothing missing, and the image could not build."""
    assert _bake_step(tmp_path, dict.fromkeys([name for name, _ in NLTK_RESOURCES], True)) == (0, "")


def test_the_bake_step_fails_and_names_what_the_index_did_not_serve(tmp_path):
    code, stderr = _bake_step(tmp_path, {"stopwords": True, "punkt_tab": False, "averaged_perceptron_tagger_eng": True})
    assert code != 0 and "NLTK did not serve ['punkt_tab']" in stderr


def test_a_missing_resource_is_asked_for_once_per_process(project, monkeypatch):
    """Two classifiers, three requests: the second construction finds everything in the process's memory of lookups."""
    asked = _no_data(monkeypatch)
    NLPContentClassifier("first")
    NLPContentClassifier("second")
    assert asked == [name for name, _ in NLTK_RESOURCES]


def test_what_nltk_already_has_is_not_downloaded(project, monkeypatch):
    """The data in the image (or on a developer's machine): found, and the index is never asked."""
    asked = _no_data(monkeypatch)
    found = [path for _, path in NLTK_RESOURCES]

    def find(path):
        if path not in found:
            raise LookupError(path)
        return path

    monkeypatch.setattr(nltk.data, "find", find)
    NLPContentClassifier("served")
    assert asked == []


def test_a_resource_kept_as_the_zip_counts(project, monkeypatch):
    """NLTK's downloader keeps the zip next to the folder it unpacks: a machine with only the zip is not asked again."""
    asked = _no_data(monkeypatch)
    zipped = {f"{path}.zip" for _, path in NLTK_RESOURCES}
    monkeypatch.setattr(nltk.data, "find", lambda path: path if path in zipped else (_ for _ in ()).throw(LookupError(path)))
    NLPContentClassifier("zipped")
    assert asked == []


def test_a_download_nltk_refuses_is_logged_once_and_not_repeated(project, monkeypatch, caplog):
    """The index answering nothing is a warning about the keyword extraction, not a crash, and not a request per run."""
    asked = _no_data(monkeypatch, served=False)
    with caplog.at_level(logging.WARNING, logger="NLP_first"):
        NLPContentClassifier("first")
    NLPContentClassifier("second")
    assert asked == [name for name, _ in NLTK_RESOURCES]
    assert "NLTK did not serve punkt_tab" in caplog.text and "keyword extraction will fail" in caplog.text


def test_an_unreachable_index_is_a_warning_too(project, monkeypatch, caplog):
    asked = _no_data(monkeypatch, broken=True)
    with caplog.at_level(logging.WARNING, logger="NLP_offline"):
        NLPContentClassifier("offline")
    assert len(asked) == len(NLTK_RESOURCES)
    assert "Could not ask NLTK for stopwords" in caplog.text and "index unreachable" in caplog.text


def _local_nltk_data() -> bool:
    try:
        return all(nlp_classifier._nltk_has(path) for _, path in NLTK_RESOURCES)
    except Exception:
        return False


@pytest.mark.skipif(not _local_nltk_data(), reason="the NLTK data is not installed on this machine (the image bakes it in)")
def test_keywords_come_out_of_the_real_tokenizers(project):
    """What the ETL gets: the nouns and adjectives of the text, lower case, without stopwords or punctuation."""
    classifier = NLPContentClassifier("real")
    keywords = classifier.extract_keywords("Large language models transform natural language processing with deep learning.")
    assert "language" in keywords and "models" in keywords
    assert not {"with", "the", "and"} & set(keywords)
    assert all(word.isalnum() and len(word) > 2 for word in keywords)
