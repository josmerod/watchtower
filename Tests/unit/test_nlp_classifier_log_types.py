"""What the classifier says when NLTK's index cannot be asked (T-479): the class of the error, its status when it carries one, and
the message of a local error.

``_download_nltk_resources`` asks NLTK for a package the image does not carry, and wrote the error of the request as it was: the
message of a request error can quote the address of the index. The line says ``error_text`` now; the level, the logger and the
words stay, and the construction goes on. The two lines of the saving and of the loading of a model quote local errors of a file
and of the pickle, in handlers that hold no request: they stay, and a test pins each.

Nothing here reaches NLTK's index and nothing is written under the checkout's ``data/``. The address and the key below are made up.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.error import HTTPError, URLError

import nltk
import pytest

import src.utils.file_system as file_system
from src.utils import nlp_classifier
from src.utils.nlp_classifier import NLTK_RESOURCES, NLPContentClassifier

NAME = "made_up"
LOGGER = f"{NLPContentClassifier.__module__}.{NAME}"  # read off the class, as it reads its own: the path of its module and the name (T-497)
HOST = "example.invalid"  # made up
KEY = "NOT-A-REAL-KEY"  # made up
KEYED = f"https://{HOST}/packages/stopwords.zip?key={KEY}"  # the address of a package of the index, as an error of the request may quote it
THE_END = "keyword extraction will fail until it is installed (the image bakes it in, T-301)"


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the logger of the classifier said at WARNING."""
    return [record.getMessage() for record in caplog.records if record.name == LOGGER and record.levelno == logging.WARNING]


@pytest.fixture
def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> SimpleNamespace:
    """A classifier built under ``tmp_path`` finds none of the packages, and ``nltk.download`` raises ``failure`` for each package
    it is asked for; every ask is kept in ``asked``."""

    def download(name: str, quiet: bool = False) -> bool:
        holder.asked.append(name)
        raise holder.failure

    holder = SimpleNamespace(asked=[], failure=None)
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)
    monkeypatch.setattr(nlp_classifier, "_LOOKED_FOR", set())
    monkeypatch.setattr(nltk.data, "find", lambda path: (_ for _ in ()).throw(LookupError(path)))
    monkeypatch.setattr(nltk, "download", download)
    caplog.set_level(logging.INFO, logger=LOGGER)
    return holder


@pytest.mark.parametrize(
    "failure, said",
    [
        # the proxy between the process and the index refuses the connection and is named with the key it was given (made up)
        (URLError(f"<urlopen error [Errno 111] Connection refused for the proxy {KEYED}>"), "URLError"),
        (ValueError(f"Error loading stopwords from {KEYED}"), "ValueError"),  # the message of the downloader, which names what it read
        (HTTPError(KEYED, 403, "Forbidden", {}, None), "HTTPError 403"),  # the index refuses the request: the class with its status
    ],
    ids=["the proxy refuses", "the downloader names what it read", "the index refuses"],
)
def test_an_error_of_the_request_is_said_by_its_class(offline: SimpleNamespace, caplog: pytest.LogCaptureFixture, failure: Exception, said: str) -> None:
    """The request raises an error whose message may quote the address of the index or of the proxy in between, key included: the
    line says the class alone, with the status when the error carries one, once per package, and the construction goes on."""
    offline.failure = failure

    classifier = NLPContentClassifier(NAME)

    assert [name for name, _ in NLTK_RESOURCES] == offline.asked
    warned = warnings_of(caplog)
    assert all(HOST not in text and KEY not in text for text in warned), warned
    assert warned == [f"Could not ask NLTK for {name} ({said}): {THE_END}" for name, _ in NLTK_RESOURCES]
    assert classifier.name == NAME


def test_a_local_error_keeps_its_message(offline: SimpleNamespace, caplog: pytest.LogCaptureFixture) -> None:
    """An error of the socket with a local message: the line keeps it, with the class."""
    offline.failure = OSError("index unreachable")

    NLPContentClassifier(NAME)

    assert warnings_of(caplog) == [f"Could not ask NLTK for {name} (OSError: index unreachable): {THE_END}" for name, _ in NLTK_RESOURCES]


def test_the_lines_of_the_model_quote_a_local_error_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The two lines that stay: the saving and the loading of a model quote a local error of the pickle, in handlers that hold no
    request. Green before the change and still: it pins what stays."""
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)
    monkeypatch.setattr(nlp_classifier, "_LOOKED_FOR", set())
    monkeypatch.setattr(nltk.data, "find", lambda path: path)  # the data is there: the index is never asked
    caplog.set_level(logging.INFO, logger=LOGGER)

    def refuses(*args: Any, **keywords: Any) -> None:
        raise ValueError("no such section")

    monkeypatch.setattr(nlp_classifier.pickle, "dump", refuses)
    monkeypatch.setattr(nlp_classifier.pickle, "load", refuses)
    classifier = NLPContentClassifier(NAME)
    classifier.vectorizer, classifier.clustering = object(), object()

    classifier.save_model(str(tmp_path / "model.pkl"))
    assert classifier.load_model(str(tmp_path / "model.pkl")) is False

    errors = [record.getMessage() for record in caplog.records if record.name == LOGGER and record.levelno == logging.ERROR]
    assert errors == ["Error saving model: no such section", "Error loading model: no such section"]
