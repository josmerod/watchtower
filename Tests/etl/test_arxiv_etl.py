"""The arXiv ETL and its classifier: building the ETL is not a request to NLTK's index (T-301).

``ArxivETL()`` builds an ``NLPContentClassifier``, which makes sure of the NLTK data it tokenizes with. The check
looked for paths NLTK never installs, so every construction of the ETL asked the index again, and asked for two
packages NLTK 3.10 no longer serves. In the image the data is baked in; here nothing reaches the network.
"""

import json
import logging
import re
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
    with caplog.at_level(logging.ERROR, logger=etl.logger.name):  # the logger of the instance, as the base class named it (T-491)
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

    with caplog.at_level(logging.INFO, logger=etl.logger.name):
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

    with caplog.at_level(logging.INFO, logger=etl.logger.name):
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
    """The first run: the fields are empty and the log says so, as before."""
    _nltk(monkeypatch, has_data=True)

    from src.etl.arxiv.arxiv_etl import ArxivETL

    etl = ArxivETL()

    with caplog.at_level(logging.INFO, logger=etl.logger.name):
        [paper] = _transform(monkeypatch, etl, [_paper("2401.12345v1", "https://github.com/owner/repo")], {})

    assert paper["github_stars"] is None and paper["github_html_url"] is None
    # The warning names the paper, never the address of the repository: an address may carry a credential
    assert caplog.text.count("Failed to fetch GitHub info for paper 2401.12345v1") == 1
    assert "https://github.com/owner/repo" not in caplog.text
    assert "they keep the values of the previous run" not in caplog.text


def test_a_previous_file_that_cannot_be_read_keeps_nothing_and_says_so(monkeypatch, caplog):
    """The GitHub fields are a cache the next run reads again when the keyless quota answers (T-344): the run goes on with empty fields, and one line
    at WARNING says that the previous values were not kept (T-496). Until 2026-12-09 such a file said nothing, and the run took its empty
    mapping for a first run."""
    _nltk(monkeypatch, has_data=True)

    from src.etl.arxiv.arxiv_etl import ArxivETL

    etl = ArxivETL()
    (etl.data_dir / "arxiv_papers_latest.json").write_text("{not json", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        [paper] = _transform(monkeypatch, etl, [_paper("2401.12345v1", "https://github.com/owner/repo")], {})

    assert paper["github_stars"] is None and paper["github_html_url"] is None
    said = "The GitHub fields of the previous papers could not be read (JSONDecodeError: " + _what_the_decoder_says("{not json") + "): none are kept in this run; the first run the keyless quota lets through reads them again"
    assert [(record.levelno, record.getMessage()) for record in caplog.records if record.levelno >= logging.WARNING] == [(logging.WARNING, said), (logging.WARNING, "Failed to fetch GitHub info for paper 2401.12345v1")]
    assert "https://github.com/owner/repo" not in caplog.text and "they keep the values of the previous run" not in caplog.text


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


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


@pytest.mark.parametrize("clock", [madrid_clock(AFTER), utc_clock(AFTER)], ids=["a machine in Madrid", "a machine in UTC"])
def test_the_stamp_of_a_processed_paper_names_utc_with_its_zone_whatever_the_clock_of_the_machine(monkeypatch, clock):
    """``processed_date`` of a paper is an aware instant in UTC, like ``generated_at`` of the statistics.

    It was the wall clock of the machine without a zone.
    """
    from src.etl.arxiv.arxiv_etl import ArxivETL

    _nltk(monkeypatch, has_data=True)
    monkeypatch.setattr(arxiv_etl, "datetime", clock)

    [paper] = _transform(monkeypatch, ArxivETL(), [_paper("2401.12345v1", None)], {})

    assert paper["processed_date"] == "2026-12-06T12:00:00+00:00"


# --- The files the dashboard reads are the run's own output: one that cannot be written fails the run ---

PAPERS = [{"id": "2401.00001v1", "title": "A paper", "categories": ["cs.LG"], "authors": ["A. Author"], "cluster_id": 1, "cluster_label": "cs.LG"}]
DASHBOARD_FILE = "arxiv_papers_latest.json"
PREVIOUS = [{"id": "the paper of the previous run"}]


def _etl_for_load(tmp_path):
    """An ETL with what ``load`` reads: its two folders and the logger. ``__init__`` builds the watcher and the classifier."""
    from src.etl.arxiv.arxiv_etl import ArxivETL

    etl = ArxivETL.__new__(ArxivETL)
    etl.data_dir = tmp_path / "data" / "arxiv"
    etl.output_dir = etl.data_dir / "output"
    etl.logger = logging.getLogger("test.arxiv_etl")
    etl.data_dir.mkdir(parents=True)
    (etl.data_dir / DASHBOARD_FILE).write_text(json.dumps(PREVIOUS), encoding="utf-8")
    return etl


def _said(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]


def _write_refusing(name: str):
    """``write_json_whole`` as the module has it, which raises on the file called ``name``."""
    real_write = arxiv_etl.write_json_whole

    def write(path, *args, **kwargs):
        if path.name == name:
            raise OSError("disk full")
        real_write(path, *args, **kwargs)

    return write


@pytest.mark.parametrize("name", [DASHBOARD_FILE, "arxiv_machine_learning_latest.json", "arxiv_robotics_latest.json"], ids=["all the papers", "the first category", "the last category"])
def test_a_file_of_the_dashboard_that_cannot_be_written_fails_the_run(tmp_path, monkeypatch, caplog, name):
    """Until 2026-12-06 ``load`` logged the error and went on: SUCCESS in the cycle over the previous file, which grew old."""
    etl = _etl_for_load(tmp_path)
    monkeypatch.setattr(arxiv_etl, "write_json_whole", _write_refusing(name))
    with caplog.at_level(logging.INFO, logger="test.arxiv_etl"), pytest.raises(OSError, match="disk full"):
        etl.load(PAPERS)

    for path in etl.data_dir.glob("*.json"):  # whole files only: what the run wrote before the failure, and the previous ones
        json.loads(path.read_text(encoding="utf-8"))
    if name == DASHBOARD_FILE:
        assert sorted(path.name for path in etl.data_dir.glob("*.json")) == [DASHBOARD_FILE]
        assert json.loads((etl.data_dir / DASHBOARD_FILE).read_text(encoding="utf-8")) == PREVIOUS
    assert _said(caplog) == []


def _break(monkeypatch, what: str) -> None:
    """Make one file of the archive impossible to write, as a full disk or a value ``pandas`` refuses would."""
    if what == "csv":

        def to_csv(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(arxiv_etl.pd.DataFrame, "to_csv", to_csv)
        return
    if what == "frame":

        def frame(*args, **kwargs):
            raise ValueError("a frame the papers refuse")

        monkeypatch.setattr(arxiv_etl.pd, "DataFrame", frame)
        return

    names = {"dated json": None, "latest json": "latest_papers.json", "statistics": "cluster_statistics.json"}
    real_write = arxiv_etl.write_json_whole

    def write(path, *args, **kwargs):
        dated = path.parent.name == "json" and path.name != "latest_papers.json"  # the dated copy under output/json/
        if path.name == names[what] or (names[what] is None and dated):
            raise OSError("disk full")
        real_write(path, *args, **kwargs)

    monkeypatch.setattr(arxiv_etl, "write_json_whole", write)


@pytest.mark.parametrize(
    ("what", "said"),
    [
        ("dated json", r"The archive papers_\d{8}_\d{6}\.json was not written \(OSError\)"),
        ("latest json", r"The archive latest_papers\.json was not written \(OSError\)"),
        ("csv", r"The archive papers_\d{8}_\d{6}\.csv was not written \(OSError\)\nThe archive latest_papers\.csv was not written \(OSError\)"),
        ("frame", r"The archive papers_\d{8}_\d{6}\.csv was not written \(ValueError\)\nThe archive latest_papers\.csv was not written \(ValueError\)"),
        ("statistics", r"The archive cluster_statistics\.json was not written \(OSError\)"),
    ],
)
def test_an_archive_file_that_cannot_be_written_is_said_and_the_run_goes_on(tmp_path, monkeypatch, caplog, what, said):
    """Nothing under ``output/`` and ``processed/`` has a reader, so the dashboard gets its files all the same. Until 2026-12-06 the
    error was an error line; and a frame ``pandas`` could not build also cost the file of the dashboard, which came after it."""
    etl = _etl_for_load(tmp_path)
    _break(monkeypatch, what)
    with caplog.at_level(logging.INFO, logger="test.arxiv_etl"):
        etl.load(PAPERS)

    assert json.loads((etl.data_dir / DASHBOARD_FILE).read_text(encoding="utf-8")) == PAPERS
    assert re.fullmatch(said, "\n".join(_said(caplog))), _said(caplog)


def test_a_good_run_writes_the_dashboard_files_and_the_archive(tmp_path, caplog):
    """Eleven whole files for the dashboard, the dated JSON and its latest twin, both CSVs and the statistics, and nothing is said."""
    etl = _etl_for_load(tmp_path)
    with caplog.at_level(logging.INFO, logger="test.arxiv_etl"):
        etl.load(PAPERS)

    assert len(sorted(etl.data_dir.glob("*.json"))) == 11
    assert json.loads((etl.data_dir / DASHBOARD_FILE).read_text(encoding="utf-8")) == PAPERS
    assert json.loads((etl.data_dir / "arxiv_machine_learning_latest.json").read_text(encoding="utf-8")) == PAPERS
    assert json.loads((etl.data_dir / "arxiv_robotics_latest.json").read_text(encoding="utf-8")) == []
    dated = list((etl.output_dir / "json").glob("papers_*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == PAPERS
    assert json.loads((etl.output_dir / "json" / "latest_papers.json").read_text(encoding="utf-8")) == PAPERS
    assert len(list((etl.output_dir / "csv").glob("*.csv"))) == 2
    assert "A. Author" in (etl.output_dir / "csv" / "latest_papers.csv").read_text(encoding="utf-8")
    assert (etl.output_dir.parent / "processed" / "cluster_statistics.json").exists()
    assert _said(caplog) == []
