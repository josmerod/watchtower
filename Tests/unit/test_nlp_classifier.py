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


def _bake_step(tmp_path: Path, served: dict[str, bool], target: str | None = None) -> tuple[int, str, list[str]]:
    """Run the Dockerfile step's Python against an NLTK that answers ``served``.

    Returns the exit code, the stderr and the folder each download was asked to
    write to. ``target`` is what ``NLTK_DATA`` holds for the step; ``None``
    leaves the variable out.
    """
    step = next(line for line in DOCKERFILE.read_text(encoding="utf-8").splitlines() if "nltk.download" in line)
    payload = re.search(r'python -c "(.*)"$', step).group(1)
    asked = tmp_path / "asked"
    (tmp_path / "nltk.py").write_text(
        "import pathlib\n"
        "\n"
        "def download(name, quiet=False, download_dir=None):\n"
        f"    pathlib.Path({str(asked)!r}).open('a').write(f'{{name}} {{download_dir}}\\n')\n"
        f"    return {served!r}.get(name, False)\n",
        encoding="utf-8",
    )
    environment = {**os.environ, "PYTHONPATH": str(tmp_path)}
    if target is None:
        environment.pop("NLTK_DATA", None)  # a developer machine may set it: the step must not lean on it
    else:
        environment["NLTK_DATA"] = target
    done = subprocess.run([sys.executable, "-c", payload], env=environment, capture_output=True, text=True)
    destinations = [line.split(" ", 1)[1] for line in asked.read_text(encoding="utf-8").splitlines()] if asked.exists() else []
    return done.returncode, done.stderr, destinations


def test_the_bake_step_passes_when_the_index_served_everything(tmp_path):
    """Exit code zero with the three resources served: the step raised on 2026-12-02 with nothing missing, and the image could not build."""
    assert _bake_step(tmp_path, dict.fromkeys([name for name, _ in NLTK_RESOURCES], True), "/usr/local/nltk_data")[:2] == (0, "")


def test_the_bake_step_fails_and_names_what_the_index_did_not_serve(tmp_path):
    code, stderr, _ = _bake_step(tmp_path, {"stopwords": True, "punkt_tab": False, "averaged_perceptron_tagger_eng": True}, "/usr/local/nltk_data")
    assert code != 0 and "NLTK did not serve ['punkt_tab']" in stderr


def test_the_bake_step_writes_where_nltk_data_points(tmp_path):
    """T-347: each download is given ``NLTK_DATA`` as its destination — the folder the recipe creates — and not the downloader's default, ``~/nltk_data``."""
    target = (tmp_path / "nltk_data").as_posix()

    code, stderr, destinations = _bake_step(tmp_path, dict.fromkeys([name for name, _ in NLTK_RESOURCES], True), target)

    assert (code, stderr) == (0, "")
    assert destinations == [target] * len(NLTK_RESOURCES)


def test_the_bake_step_fails_when_nltk_data_is_not_set(tmp_path):
    """Without the variable the step stops: it must not fall back to the downloader's default folder."""
    code, stderr, destinations = _bake_step(tmp_path, dict.fromkeys([name for name, _ in NLTK_RESOURCES], True))

    assert code != 0 and "'NLTK_DATA'" in stderr
    assert destinations == []  # nothing was downloaded before it noticed


def test_the_recipe_creates_the_folder_it_names():
    """The folder is created in the step that downloads into it: ``nltk.download`` writes only into one that exists."""
    lines = DOCKERFILE.read_text(encoding="utf-8").splitlines()
    step = next(line for line in lines if "nltk.download" in line)
    assert step.startswith('RUN mkdir -p "$NLTK_DATA" && ')
    assert [line for line in lines if line.startswith("ENV NLTK_DATA=")] == ["ENV NLTK_DATA=/usr/local/nltk_data"]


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


def _said(caplog, classifier) -> str:
    """What the classifier's own logger said, as ``caplog`` heard it. Its name is read off the classifier and never typed: it is known
    only once the classifier is built, and its building is what logs (T-491)."""
    return " ".join(record.getMessage() for record in caplog.records if record.name == classifier.logger.name)


def test_a_download_nltk_refuses_is_logged_once_and_not_repeated(project, monkeypatch, caplog):
    """The index answering nothing is a warning about the keyword extraction, not a crash, and not a request per run."""
    asked = _no_data(monkeypatch, served=False)
    with caplog.at_level(logging.WARNING):  # every logger: the classifier's own is read off it once it is built
        first = NLPContentClassifier("first")
    NLPContentClassifier("second")
    assert asked == [name for name, _ in NLTK_RESOURCES]
    said = _said(caplog, first)
    assert "NLTK did not serve punkt_tab" in said and "keyword extraction will fail" in said


def test_an_unreachable_index_is_a_warning_too(project, monkeypatch, caplog):
    asked = _no_data(monkeypatch, broken=True)
    with caplog.at_level(logging.WARNING):  # every logger, as above
        offline = NLPContentClassifier("offline")
    assert len(asked) == len(NLTK_RESOURCES)
    said = _said(caplog, offline)
    assert "Could not ask NLTK for stopwords" in said and "index unreachable" in said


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
