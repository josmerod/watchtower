"""The JSON of an ETL is written whole, or not at all: a write that cannot be finished leaves the previous files as they were.

``BUILDERS`` has an entry per module: how to run its save step with its output under ``tmp_path``, and the folder its JSON
files land in. The tests run for every entry, so no write is left untested: one run after the other, each JSON write of the
module is the one that fails, the dated copy, the latest one and whatever else the run writes. (A first version of these tests
failed the first write only, and a dump in place of the latest file survived it.) No request leaves: a save step makes none,
and a step that reads the network gets it faked.
"""

import importlib
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from Tests.etl import etl_json_whole_support as whole
from src.etl.spanish_public_aid._portal_base import PortalAidETL
from src.exceptions.etl import ETLError
from src.models.spanish_public_aid import AidKind, AidTerritory

STAMP = datetime(2026, 12, 6, 6, 0, 0)


def _module(dotted: str):
    return importlib.import_module(dotted)


def _under(root: Path, module, monkeypatch) -> Path:
    """Point a module that writes under ``get_project_root()`` at ``root``."""
    monkeypatch.setattr(module, "get_project_root", lambda: str(root))
    return root


# --- adhd ---


def _adhd_publications(root: Path, monkeypatch) -> whole.Saver:
    """``ADHDPublicationETL.load``: a dated copy and ``latest_papers.json`` under ``adhd_publications/output/json/``. The clock is
    frozen: the dated copy is named after the time of the run. The folder is the base class that makes it, when the ETL is built."""
    etl = whole.etl_without_a_run("src.etl.adhd.adhd_publications_etl", "ADHDPublicationETL", root / "data" / "adhd_publications" / "output")
    etl.output_dir.mkdir(parents=True)
    whole.freeze_clock(_module("src.etl.adhd.adhd_publications_etl"), monkeypatch, STAMP)
    return whole.saver(
        etl.load,
        root / "data" / "adhd_publications",
        good=lambda **extra: [whole.record(**extra)],
        refused=lambda **extra: [whole.record(**extra), whole.refused(**extra)],
    )


# --- ai_platforms ---


def _ollama_library(root: Path, monkeypatch) -> whole.Saver:
    """``save_ollama_library``: a dated copy and the latest one under ``data/ai_platforms/``."""
    module = _module("src.etl.ai_platforms.ollama_library_etl")
    _under(root, module, monkeypatch)
    return whole.saver(module.save_ollama_library, root / "data" / "ai_platforms")


def _replicate_models(root: Path, monkeypatch) -> whole.Saver:
    """``save_replicate``: a dated copy and the latest one under ``data/ai_platforms/``."""
    module = _module("src.etl.ai_platforms.replicate_models_etl")
    _under(root, module, monkeypatch)
    return whole.saver(module.save_replicate, root / "data" / "ai_platforms")


def _replicate_explore(root: Path, monkeypatch) -> whole.Saver:
    """``save_replicate_explore``: a dated copy and the latest one under ``data/ai_platforms/``."""
    module = _module("src.etl.ai_platforms.replicate_explore_playwright_etl")
    _under(root, module, monkeypatch)
    return whole.saver(module.save_replicate_explore, root / "data" / "ai_platforms")


# --- analytics ---


def _trends(root: Path, monkeypatch) -> whole.Saver:
    """``save_trends``: a dated copy and the latest one. Its folder is a constant of the module, taken from the root at import."""
    module = _module("src.etl.analytics.trends_etl")
    out = root / "data" / "analytics" / "trends"
    monkeypatch.setattr(module, "OUTPUT_DIR", out)
    return whole.saver(module.save_trends, out)


def _weekly_digest(root: Path, monkeypatch) -> whole.Saver:
    """``save_digest``: the dated copy, the latest one and its summary under ``data/insights/``, then the run summary of the base
    class under ``output/``. The digest is built once, without inputs (every section degrades to empty), and only its top terms
    change from one run to the other: a digest built per run would carry a new ``generated_at``, and the latest file would
    rightly differ from the one of the run before. Its clocks are frozen for the same reason: the run summary carries the time
    of the run, and names its dated copy after it."""
    module = _module("src.etl.analytics.weekly_digest_etl")
    for clock in (module, _module("src.etl.run_summary")):
        monkeypatch.setattr(clock, "utc_now", lambda: STAMP)
    out = root / "data" / "insights"
    digest = module.build_digest(data_root=root / "nowhere")
    assert digest["top_terms"] == []  # the records of the test are its only items
    return whole.saver(lambda records: module.save_digest({**digest, "top_terms": records}, output_dir=out), out)


# --- arxiv ---


def _alphaxiv(root: Path, monkeypatch) -> whole.Saver:
    """``save_trending_papers``: the latest file alone, under ``data/arxiv/``."""
    module = _module("src.etl.arxiv.alphaxiv_trending_etl")
    _under(root, module, monkeypatch)
    return whole.saver(module.save_trending_papers, root / "data" / "arxiv")


def _hf_daily_papers(root: Path, monkeypatch) -> whole.Saver:
    """``save_daily_papers``: a dated copy and the latest one under ``data/arxiv/``."""
    module = _module("src.etl.arxiv.hf_daily_papers_etl")
    _under(root, module, monkeypatch)
    return whole.saver(module.save_daily_papers, root / "data" / "arxiv")


def _hf_citation_cache(root: Path, monkeypatch) -> whole.Saver:
    """``save_citation_cache``: the cache of the citations, one file under ``data/arxiv/``. A write that fails is a warning
    there, never the error of the run; a value ``json`` refuses is still raised."""
    module = _module("src.etl.arxiv.hf_daily_papers_etl")
    _under(root, module, monkeypatch)
    return whole.saver(lambda records: module.save_citation_cache({str(number): record for number, record in enumerate(records)}), root / "data" / "arxiv", raises_on_write=False)


def _arxiv(root: Path, monkeypatch) -> whole.Saver:
    """``ArxivETL.load``: the latest file of the dashboard and its ten splits by category under ``data/``, then a dated copy and
    ``latest_papers.json`` under ``arxiv/output/json/``, and the cluster statistics under ``arxiv/processed/``. A write of the
    dashboard that fails is the error of the run; one of the archive, which no reader opens, is a warning. The clock is frozen:
    the dated copy and the statistics carry the time of the run."""
    etl = whole.etl_without_a_run("src.etl.arxiv.arxiv_etl", "ArxivETL", root / "data" / "arxiv" / "output")
    etl.data_dir = root / "data"
    etl.data_dir.mkdir(parents=True)  # the base class makes it when the ETL is built
    whole.freeze_clock(_module("src.etl.arxiv.arxiv_etl"), monkeypatch, STAMP)

    def good(**extra) -> list[dict]:
        return [whole.dict_record(categories=["cs.LG"], cluster_id=1, cluster_label="learning", **extra)]

    def refused(**extra) -> list[dict]:
        # The first write, the file of the dashboard with all the papers, refuses it: nothing of the run reaches a file.
        return [whole.refused_dict_record(categories=[], cluster_id=1, cluster_label="learning", **extra)]

    return whole.saver(etl.load, root / "data", good=good, refused=refused, raises_on_write=None)


# --- courses ---


def _aws_skill_builder(root: Path, monkeypatch) -> whole.Saver:
    """``AwsSkillBuilderETL.load``: the courses file alone, under ``data/courses/``."""
    etl = whole.etl_without_a_run("src.etl.courses.aws_skill_builder_etl", "AwsSkillBuilderETL", root / "data" / "aws_skill_builder_etl" / "output")
    etl.courses_file = root / "data" / "courses" / "aws_skill_builder.json"
    return whole.saver(etl.load, root / "data" / "courses", default="str")


def _gcp_skills_boost(root: Path, monkeypatch) -> whole.Saver:
    """``GcpSkillsBoostETL.load``: the courses file alone, under ``data/courses/``."""
    etl = whole.etl_without_a_run("src.etl.courses.gcp_skills_boost_etl", "GcpSkillsBoostETL", root / "data" / "gcp_skills_boost_etl" / "output")
    etl.courses_file = root / "data" / "courses" / "gcp_skills_boost.json"
    return whole.saver(etl.load, root / "data" / "courses", default="str")


def _ms_applied(root: Path, monkeypatch) -> whole.Saver:
    """``MsAppliedSkillsETL.load``: the file of the Applied Skills under ``data/courses/``, each record with its retirement notice
    read out of its description."""
    etl = whole.etl_without_a_run("src.etl.courses.ms_applied_skills_etl", "MsAppliedSkillsETL", root / "data" / "ms_applied_skills_etl" / "output")
    etl.output_file = root / "data" / "courses" / "ms_applied_skills.json"
    return whole.saver(
        etl.load,
        root / "data" / "courses",
        good=lambda **extra: [whole.record(description="A credential that is current.", **extra)],
        refused=lambda **extra: [whole.record(description="A credential that is current.", **extra), whole.refused(description="Another one.")],
    )


def _udemy(root: Path, monkeypatch) -> whole.Saver:
    """``UdemySpreadsheetETL.load``: the file the dashboard reads under ``data/udemy/``, and ``latest.json`` under ``output/``.
    A write that fails raises for the first and is kept silent for the second. The folder is the base class that makes it, when
    the ETL is built."""
    etl = whole.etl_without_a_run("src.etl.courses.udemy_spreadsheet_etl", "UdemySpreadsheetETL", root / "data" / "udemy" / "output")
    etl.data_dir.mkdir(parents=True)
    return whole.saver(etl.load, root / "data" / "udemy", default="str", raises_on_write=None)


def _linkedin(root: Path, monkeypatch) -> whole.Saver:
    """``LinkedInLearningETL.load``: the courses file and the file about the last run under ``data/linkedin_learning/``. The
    courses of the file are merged with the new ones by URL: the same records give the same file from one run to the other. The
    clock is frozen: the file about the last run carries the time of the run. The folder is the base class that makes it."""
    module = _module("src.etl.courses.linkedin_learning_etl")
    etl = whole.etl_without_a_run("src.etl.courses.linkedin_learning_etl", "LinkedInLearningETL", root / "data" / "linkedin_learning" / "output")
    etl.data_dir.mkdir(parents=True)
    etl.name = "linkedin_learning"  # the reading of the file of the run before names its ETL in the error it ends with (T-496)
    whole.freeze_clock(module, monkeypatch, STAMP)
    return whole.saver(
        etl.load,
        root / "data" / "linkedin_learning",
        good=lambda **extra: [whole.record(url="https://example.test/1", scraped_at="2026-12-06T06:00:00+00:00", **extra)],
        default="str",
    )


# --- deals ---


def _lifetimo(root: Path, monkeypatch) -> whole.Saver:
    """``LifetimoETL.load``: the deals file alone, under ``data/deals/``, two levels above the folder of the ETL."""
    etl = whole.etl_without_a_run("src.etl.deals.lifetimo_etl", "LifetimoETL", root / "data" / "lifetimo_etl" / "output")
    return whole.saver(etl.load, root / "data" / "deals")


# --- fourchan ---


def _fourchan(root: Path, monkeypatch) -> whole.Saver:
    """``FourChanGeneralsETL.load``: the dated copy the base class writes, and ``latest.json`` under ``output/``. The folder is
    the base class that makes it, when the ETL is built."""
    etl = whole.etl_without_a_run("src.etl.fourchan.fourchan_generals_etl", "FourChanGeneralsETL", root / "data" / "4chan_generals" / "output")
    etl.name = "4chan_generals"
    etl._missing = {}  # no board gave nothing in a run: ``load`` keeps nothing of a previous file (T-519)
    etl.output_dir.mkdir(parents=True)
    return whole.saver(etl.load, root / "data" / "4chan_generals", default="str")


# --- games ---


def _itchio(root: Path, monkeypatch) -> whole.Saver:
    """``get_itchio_trending``: ``itchio_trending.json`` under ``data/games/``, out of a table that pandas wrote onto the file
    itself. The page is faked with one card per record, a game with its title, author, price and link. The folder the module asks
    for by a relative name is made under the root. The clock is frozen: every record carries the time of the run."""
    module = _module("src.etl.games.games_get_itchio_trending")
    _under(root, module, monkeypatch)
    monkeypatch.setattr(module, "ensure_directories", lambda directories: [(root / name).mkdir(parents=True, exist_ok=True) for name in directories])
    whole.freeze_clock(module, monkeypatch, STAMP)

    def page(records: list) -> str:
        return "<html><body>" + "".join(f"<div class='game_cell'><div class='game_title'><a href='{game['link']}'>{game['title']}</a></div><div class='game_author_name'><a>{game['author']}</a></div><div class='price_value'>{game['price']}</div></div>" for game in records) + "</body></html>"

    def run(records: list) -> None:
        answer = SimpleNamespace(content=page(records).encode("utf-8"), status_code=200)
        monkeypatch.setattr(module.requests, "get", lambda url, **options: answer)
        module.get_itchio_trending()

    return whole.saver(run, root / "data" / "games", good=lambda **extra: [whole.dict_record(author="A studio", price="Free", link="https://example.test/1", **extra)])


# --- goldigging ---


def _audible(root: Path, monkeypatch) -> whole.Saver:
    """``AudibleReleasesETL.load``: ``audible_releases_latest.json`` under ``audible_releases/output/``. A write that fails ends the
    run with ``ETLError`` now (T-506); a value ``json`` refuses is an error line there still. The folder is the base class that makes it."""
    etl = whole.etl_without_a_run("src.etl.goldigging.audible_releases_etl", "AudibleReleasesETL", root / "data" / "audible_releases" / "output")
    etl.output_dir.mkdir(parents=True)
    etl.name = "audible_releases"  # the failed write of the JSON names its ETL in the error the run ends with (T-506)
    return whole.saver(etl.load, root / "data" / "audible_releases", raises_on_refused=False)


def _scraper(module_path: str, class_name: str, folder: Path) -> Any:
    """A course scraper built with ``__new__`` and its three paths: ``__init__`` reads the root and makes the folders of a run."""
    cls = getattr(_module(module_path), class_name)
    scraper = cls.__new__(cls)
    scraper.output_dir = str(folder)
    scraper.courses_file = str(folder / "coursera_courses.json")
    scraper.last_run_file = str(folder / "last_run_info.json")
    return scraper


def _coursera(root: Path, monkeypatch) -> whole.Saver:
    """``CourseraScraper.save_courses``: the catalog, which the module already writes beside itself and moves over, and the file
    about the last run under ``data/coursera/``. The catalog of the run before is there from the start: the courses of a run are
    merged into it, and the file about the run counts the duplicates the merge left. The clock is frozen: it carries the time of
    the run."""
    module = _module("src.etl.goldigging.goldigging_coursera_courses")
    folder = root / "data" / "coursera"
    folder.mkdir(parents=True)
    whole.freeze_clock(module, monkeypatch, STAMP)
    course = whole.dict_record(url="https://example.test/1")
    (folder / "coursera_courses.json").write_text(json.dumps([course]), encoding="utf-8")
    scraper = _scraper("src.etl.goldigging.goldigging_coursera_courses", "CourseraScraper", folder)
    return whole.saver(
        scraper.save_courses,
        folder,
        good=lambda **extra: [whole.dict_record(url="https://example.test/1", **extra)],
        # With a URL of its own: the step drops a course that states none, before anything is written
        refused=lambda **extra: [whole.dict_record(url="https://example.test/1", **extra), whole.refused_dict_record(url="https://example.test/2", **extra)],
    )


def _deeplearningai(root: Path, monkeypatch) -> whole.Saver:
    """``ClassCentralScraper.save_courses``: the catalog, which the module already writes beside itself and moves over, and the
    file about the last run under ``data/classcentral/``. The clock is frozen: it carries the time of the run."""
    module = _module("src.etl.goldigging.goldigging_deeplearningai_courses")
    folder = root / "data" / "classcentral"
    folder.mkdir(parents=True)
    whole.freeze_clock(module, monkeypatch, STAMP)
    return whole.saver(_scraper("src.etl.goldigging.goldigging_deeplearningai_courses", "ClassCentralScraper", folder).save_courses, folder)


def _pluralsight(root: Path, monkeypatch) -> whole.Saver:
    """``PluralsightETL.load``: ``pluralsight_courses.json`` under ``pluralsight_courses/output/``, merged with the courses of the
    file: the same course twice gives the file of the run before. The folder is the base class that makes it."""
    etl = whole.etl_without_a_run("src.etl.goldigging.goldigging_pluralsight_courses", "PluralsightETL", root / "data" / "pluralsight_courses" / "output")
    etl.output_dir.mkdir(parents=True)
    etl.name = "pluralsight_courses"  # the reading of the file of the run before names its ETL in the error it ends with (T-496)
    return whole.saver(etl.load, root / "data" / "pluralsight_courses", default="str", good=lambda **extra: [whole.record(url="https://example.test/1", scraped_at="2026-12-06T06:00:00+00:00", **extra)])


def _scavenging(root: Path, monkeypatch) -> whole.Saver:
    """``_write_output``: ``courses_rss_entries.json`` under ``data/goldigging_scavenging/output/``; its caller makes
    the folder. A write that fails raises ``ETLError`` out of the helper and its callers (T-506); a value ``json`` refuses is an
    error line there still."""
    module = _module("src.etl.goldigging.goldigging_scavenging_etl")
    folder = root / "data" / "goldigging_scavenging" / "output"
    folder.mkdir(parents=True)
    return whole.saver(lambda records: module._write_output(records, folder / "courses_rss_entries.json"), folder, raises_on_refused=False)


def _gumroad(root: Path, monkeypatch) -> whole.Saver:
    """``GumroadScraperETL.load``: ``gumroad_free_products.json`` under ``gumroad_scraper/output/``, as a first run writes it,
    without the merge with the file. A write that fails ends the run with ``ETLError`` now (T-506). The folder is the base class
    that makes it."""
    etl = whole.etl_without_a_run("src.etl.goldigging.gumroad_scraper_etl", "GumroadScraperETL", root / "data" / "gumroad_scraper" / "output")
    etl.output_dir.mkdir(parents=True)
    etl.first_run = True
    etl.name = "gumroad_scraper"  # the failed write of the JSON names its ETL in the error the run ends with (T-506)
    return whole.saver(etl.load, root / "data" / "gumroad_scraper", default="str", good=lambda **extra: [whole.record(**extra)])


def _book(**fields) -> SimpleNamespace:
    """A book as ``humble_books_etl`` reads one: its fields, and one offer without dates."""
    offer = SimpleNamespace(bundle="A bundle", humble_url="", starts_at=None, ends_at=None)
    return SimpleNamespace(title=whole.TITLE, url="https://example.test/1", authors="An author", rating=None, rating_count=0, formats=["ebook"], offers=[offer], **fields)


def _humble(root: Path, monkeypatch) -> whole.Saver:
    """``HumbleBooksETL.load``: ``humble_books_latest.json`` under ``humble_books/output/``, one record per book in the shape the
    Scavenging tab reads. The folder is the base class that makes it."""
    etl = whole.etl_without_a_run("src.etl.goldigging.humble_books_etl", "HumbleBooksETL", root / "data" / "humble_books" / "output")
    etl.output_dir.mkdir(parents=True)
    return whole.saver(etl.load, root / "data" / "humble_books", good=lambda **extra: [_book(**extra)])


def _viajeros(root: Path, monkeypatch) -> whole.Saver:
    """``ViajerosPrivatasETL.load``: ``viajeros_piratas_deals.json`` under ``viajeros_piratas/output/``. A write that fails ends
    the run with ``ETLError`` now (T-506). The folder is the base class that makes it."""
    etl = whole.etl_without_a_run("src.etl.goldigging.viajeros_piratas_etl", "ViajerosPrivatasETL", root / "data" / "viajeros_piratas" / "output")
    etl.output_dir.mkdir(parents=True)
    etl.name = "viajeros_piratas"  # the failed write of the JSON names its ETL in the error the run ends with (T-506)
    return whole.saver(etl.load, root / "data" / "viajeros_piratas", default="str", good=lambda **extra: [whole.record(**extra)])


# --- github ---


def _github_trending(root: Path, monkeypatch) -> whole.Saver:
    """``save_github_trending``: a dated copy and the latest one under ``data/github/``. The clock is frozen: the dated copy
    is named after the time of the run."""
    module = _module("src.etl.github.github_trending_etl")
    _under(root, module, monkeypatch)
    whole.freeze_clock(module, monkeypatch, STAMP)
    return whole.saver(module.save_github_trending, root / "data" / "github")


def _stack_eol(root: Path, monkeypatch) -> whole.Saver:
    """``save_stack_eol``: a dated copy, ``eol_latest.json`` and the summary of the run beside them under ``data/stack/``, and
    the summary of the base class under ``output/``. The clocks are frozen: the envelope and the summaries carry the time of
    the run, and two of the files are named after it. The figures are those of a run where the one tracked product answered."""
    module = _module("src.etl.github.stack_eol_etl")
    _under(root, module, monkeypatch)
    for clock in (module, _module("src.etl.run_summary")):
        whole.freeze_clock(clock, monkeypatch, STAMP)
    stats = {"products_ok": 1, "products_tracked_expected": 1, "errors": {}, "errors_detail": []}
    return whole.saver(lambda records: module.save_stack_eol(records, dict(stats)), root / "data" / "stack")


def _stack_releases(root: Path, monkeypatch) -> whole.Saver:
    """``save_stack_releases``: a dated copy, ``stack_releases_latest.json`` and the summary of the run beside them under
    ``data/github/``, and the summary of the base class under ``output/``. The clocks are frozen: the summaries carry the time
    of the run, and two of the files are named after it. The figures are those of a run where the one repository answered."""
    module = _module("src.etl.github.stack_releases_etl")
    _under(root, module, monkeypatch)
    for clock in (module, _module("src.etl.run_summary")):
        whole.freeze_clock(clock, monkeypatch, STAMP)
    stats = {"repos_ok": 1, "repos_total": 1, "errors_detail": []}
    return whole.saver(lambda records: module.save_stack_releases(records, dict(stats)), root / "data" / "github")


# --- intelligence ---


def _lesswrong(root: Path, monkeypatch) -> whole.Saver:
    """``save_lesswrong``: a dated copy and the latest one under ``data/lesswrong/``. The clock is frozen: the dated copy is
    named after the time of the run."""
    module = _module("src.etl.intelligence.lesswrong_etl")
    _under(root, module, monkeypatch)
    whole.freeze_clock(module, monkeypatch, STAMP)
    return whole.saver(module.save_lesswrong, root / "data" / "lesswrong")


def _nvd(root: Path, monkeypatch) -> whole.Saver:
    """``NVDEtl.load``: a dated copy and the latest one under ``nvd_cve/output/``. A write that fails raises the ETL's own
    ``LoadError``. The clock is frozen: the dated copy is named after the time of the run. The folder is the base class that
    makes it, when the ETL is built."""
    etl = whole.etl_without_a_run("src.etl.intelligence.nvd_cve_etl", "NVDEtl", root / "data" / "nvd_cve" / "output")
    etl.output_dir.mkdir(parents=True)
    whole.freeze_clock(_module("src.etl.intelligence.nvd_cve_etl"), monkeypatch, STAMP)
    return whole.saver(etl.load, root / "data" / "nvd_cve", default="str")


# --- markets ---


def _coingecko(root: Path, monkeypatch) -> whole.Saver:
    """``save_markets``: a dated copy and the latest one under ``data/markets/``. The clock is frozen: the dated copy is named
    after the time of the run."""
    module = _module("src.etl.markets.coingecko_etl")
    _under(root, module, monkeypatch)
    whole.freeze_clock(module, monkeypatch, STAMP)
    return whole.saver(module.save_markets, root / "data" / "markets")


# --- neurodivergent ---

# A location that lands in the four files of the specialized datasets.
LOCATION = {"data_type": "location", "adhd_friendliness_score": 9, "sensory_assessment": {"overall_sensory_load": "low"}, "recommended_activities": ["hyperfocus_sessions"], "escape_route_rating": {"ease": "easy"}}


def _adhd_locations(root: Path, monkeypatch) -> whole.Saver:
    """``ADHDFriendlyLocationsETL.load``: a dated copy, ``latest_adhd_locations.json`` and the four files of the specialized datasets
    under ``adhd_friendly_locations/output/``. The clock is frozen: the dated copy is named after the time of the run. The folder is
    the base class that makes it."""
    etl = whole.etl_without_a_run("src.etl.neurodivergent.adhd_friendly_locations_etl", "ADHDFriendlyLocationsETL", root / "data" / "adhd_friendly_locations" / "output")
    etl.output_dir.mkdir(parents=True)
    whole.freeze_clock(_module("src.etl.neurodivergent.adhd_friendly_locations_etl"), monkeypatch, STAMP)
    return whole.saver(etl.load, root / "data" / "adhd_friendly_locations", good=lambda **extra: [whole.dict_record(**LOCATION, **extra)], default="str")


# --- rss_feeds ---


def _rss_feeds(root: Path, monkeypatch) -> whole.Saver:
    """``RSSFeedETL.load``: a dated copy and ``latest.json`` under ``rss_feeds/output/``; the step makes its folder. The clock is
    frozen: the dated copy is named after the time of the run."""
    module = _module("src.etl.rss_feeds.rss_feed_etl")
    etl = whole.etl_without_a_run("src.etl.rss_feeds.rss_feed_etl", "RSSFeedETL", root / "data" / "rss_feeds" / "output")
    etl._missing = {}  # no feed gave nothing in a run: ``load`` keeps nothing of a previous file (T-519)
    whole.freeze_clock(module, monkeypatch, STAMP)
    return whole.saver(etl.load, root / "data" / "rss_feeds")


# --- security ---


def _osv_stack(root: Path, monkeypatch) -> whole.Saver:
    """``save_stack_advisories``: the envelope, a dated copy and the latest one under ``data/security/``. The clock is frozen:
    the envelope carries the time of the run and names its dated copy after it. Each record is a service with one advisory."""
    module = _module("src.etl.security.osv_stack_advisories_etl")
    _under(root, module, monkeypatch)
    whole.freeze_clock(module, monkeypatch, STAMP)
    return whole.saver(
        module.save_stack_advisories,
        root / "data" / "security",
        good=lambda **extra: [whole.dict_record(advisories=[{"id": "GHSA-0000-0000-0000"}], **extra)],
    )


def _security_entries(root: Path, monkeypatch) -> whole.Saver:
    """``save_security_entries``: the envelope, a dated copy and the latest one under ``data/security/``. The clock is frozen:
    the envelope carries the time of the run and names its dated copy after it."""
    module = _module("src.etl.security.security_feeds_etl")
    _under(root, module, monkeypatch)
    whole.freeze_clock(module, monkeypatch, STAMP)
    return whole.saver(module.save_security_entries, root / "data" / "security")


# --- spanish_public_aid ---


class _Portal(PortalAidETL):
    """The base of the portals made concrete: its ``load`` is what is under test."""

    def extract(self) -> list[dict[str, Any]]:
        return []


class _Aid:
    """A record as ``PortalAidETL.load`` reads one: its kind, an ``AidKind``, which its dump gives as JSON does."""

    def __init__(self, **fields: Any) -> None:
        self.__dict__.update(fields)

    def model_dump(self, mode: str = "python") -> dict[str, Any]:
        return {name: value.value if isinstance(value, AidKind) else value for name, value in self.__dict__.items()}


def _public_aid(root: Path, monkeypatch) -> whole.Saver:
    """``PortalAidETL.load``, the base of the seven portal ETLs: a dated copy and the latest file under
    ``spanish_public_aid/output/``, with the metadata beside the items. The clock is frozen: the metadata carries the time
    of the run and names the dated copy after it."""
    module = _module("src.etl.spanish_public_aid._portal_base")
    etl = whole.etl_of_class(_Portal, root / "data" / "spanish_public_aid" / "test" / "output")
    etl.portal, etl.file_stem, etl.source_name, etl.attribution = "test", "aid_test", "A portal", None
    etl.territory = AidTerritory.VALENCIA
    etl.records_dir = root / "data" / "spanish_public_aid" / "output"
    etl.records_dir.mkdir(parents=True)
    whole.freeze_clock(module, monkeypatch, STAMP)
    return whole.saver(
        etl.load,
        root / "data" / "spanish_public_aid",
        good=lambda **extra: [_Aid(id="test:1", kind=AidKind.CALL, title=whole.TITLE, **extra)],
        refused=lambda **extra: [_Aid(id="test:1", kind=AidKind.CALL, title=whole.TITLE, **extra), _Aid(id="test:2", kind=AidKind.CALL, title="long " * 50, tags={1, 2})],
    )


# --- substack ---


def _substack(root: Path, monkeypatch) -> whole.Saver:
    """``SubstackETL.load``: a dated copy and ``latest.json`` under ``substack/output/``; the step makes its folder. The clock is
    frozen: the dated copy is named after the time of the run."""
    module = _module("src.etl.substack.substack_etl")
    etl = whole.etl_without_a_run("src.etl.substack.substack_etl", "SubstackETL", root / "data" / "substack" / "output")
    etl._missing = {}  # no newsletter gave nothing in a run: ``load`` keeps nothing of a previous file (T-519)
    whole.freeze_clock(module, monkeypatch, STAMP)
    return whole.saver(etl.load, root / "data" / "substack")


# --- youtube_shorts ---


def _youtube_shorts(root: Path, monkeypatch) -> whole.Saver:
    """``main``: ``youtube_videos.json`` under ``data/youtube/<channel>/``, merged by id with the file of the run before; the same
    short twice gives the file of the run before. The channel is read through a fake that answers the records."""
    module = _module("src.etl.youtube_shorts_etl")
    _under(root, module, monkeypatch)

    def run(records: list) -> None:
        monkeypatch.setattr(module, "get_video_metadata", lambda url, limit: records)
        module.main(SimpleNamespace(limit=50))

    return whole.saver(
        run,
        root / "data" / "youtube",
        good=lambda **extra: [whole.dict_record(id="1", **extra)],
        refused=lambda **extra: [whole.dict_record(id="1", **extra), whole.refused_dict_record(id="2", **extra)],
    )


BUILDERS = {
    "adhd/adhd_publications_etl.py::load": _adhd_publications,
    "ai_platforms/ollama_library_etl.py": _ollama_library,
    "ai_platforms/replicate_models_etl.py": _replicate_models,
    "ai_platforms/replicate_explore_playwright_etl.py": _replicate_explore,
    "analytics/trends_etl.py": _trends,
    "analytics/weekly_digest_etl.py": _weekly_digest,
    "arxiv/alphaxiv_trending_etl.py": _alphaxiv,
    "arxiv/arxiv_etl.py::load": _arxiv,
    "arxiv/hf_daily_papers_etl.py::save_daily_papers": _hf_daily_papers,
    "arxiv/hf_daily_papers_etl.py::save_citation_cache": _hf_citation_cache,
    "courses/aws_skill_builder_etl.py": _aws_skill_builder,
    "courses/gcp_skills_boost_etl.py": _gcp_skills_boost,
    "courses/ms_applied_skills_etl.py": _ms_applied,
    "courses/udemy_spreadsheet_etl.py": _udemy,
    "courses/linkedin_learning_etl.py::load": _linkedin,
    "deals/lifetimo_etl.py": _lifetimo,
    "fourchan/fourchan_generals_etl.py": _fourchan,
    "games/games_get_itchio_trending.py": _itchio,
    "github/github_trending_etl.py": _github_trending,
    "github/stack_eol_etl.py::save_stack_eol": _stack_eol,
    "github/stack_releases_etl.py::save_stack_releases": _stack_releases,
    "goldigging/audible_releases_etl.py::load": _audible,
    "goldigging/goldigging_coursera_courses.py::save_courses": _coursera,
    "goldigging/goldigging_deeplearningai_courses.py::save_courses": _deeplearningai,
    "goldigging/goldigging_pluralsight_courses.py::load": _pluralsight,
    "goldigging/goldigging_scavenging_etl.py::_write_output": _scavenging,
    "goldigging/gumroad_scraper_etl.py::load": _gumroad,
    "goldigging/humble_books_etl.py::load": _humble,
    "goldigging/viajeros_piratas_etl.py::load": _viajeros,
    "intelligence/lesswrong_etl.py": _lesswrong,
    "intelligence/nvd_cve_etl.py::load": _nvd,
    "markets/coingecko_etl.py": _coingecko,
    "neurodivergent/adhd_friendly_locations_etl.py::load": _adhd_locations,
    "rss_feeds/rss_feed_etl.py::load": _rss_feeds,
    "security/osv_stack_advisories_etl.py": _osv_stack,
    "security/security_feeds_etl.py::save_security_entries": _security_entries,
    "spanish_public_aid/_portal_base.py::load": _public_aid,
    "substack/substack_etl.py::load": _substack,
    "youtube_shorts_etl.py::main": _youtube_shorts,
}

# The save steps that write a value ``json`` does not know through ``str``, as their dump in place did: they refuse nothing.
THROUGH_STR = {
    "courses/aws_skill_builder_etl.py",
    "courses/gcp_skills_boost_etl.py",
    "courses/udemy_spreadsheet_etl.py",
    "courses/linkedin_learning_etl.py::load",
    "fourchan/fourchan_generals_etl.py",
    "goldigging/goldigging_pluralsight_courses.py::load",
    "goldigging/gumroad_scraper_etl.py::load",
    "goldigging/viajeros_piratas_etl.py::load",
    "intelligence/nvd_cve_etl.py::load",
    "neurodivergent/adhd_friendly_locations_etl.py::load",
}

# The save steps through which no value ``json`` refuses can reach a file: the records come out of a page as text, or are
# copied into the file field by field.
NO_REFUSED_DATA = {
    "games/games_get_itchio_trending.py",
    "goldigging/humble_books_etl.py::load",
}


def _saver(key: str, tmp_path: Path, monkeypatch) -> whole.Saver:
    root = tmp_path / "project"
    return BUILDERS[key](root, monkeypatch)


@pytest.mark.parametrize("key", sorted(BUILDERS))
def test_a_good_run_writes_whole_documents_and_no_temporary_file(tmp_path, monkeypatch, key):
    """Every file under the folder parses, one holds the non-ASCII as it is (two-space indent, nothing escaped), and no
    temporary file is left anywhere under the root."""
    saver = _saver(key, tmp_path, monkeypatch)

    saver.run(saver.good())

    files = whole.json_files(saver.folder)
    assert files, "nothing was written"
    for name, content in files.items():
        json.loads(content)
    assert any(whole.TITLE.encode("utf-8") in content for content in files.values()), "the non-ASCII was escaped"
    assert whole.temporary_files(tmp_path) == []


@pytest.mark.parametrize("key", sorted(BUILDERS))
def test_every_write_that_cannot_be_finished_leaves_the_previous_files_as_they_were(tmp_path, monkeypatch, key):
    """On a full disk a write stops after one brace. One run after the other, each JSON write of the module is the one that
    fails. The files of the run before are then whole and as they were; a file of the failing run written before the failure
    is whole; no temporary file is left behind."""
    saver = _saver(key, tmp_path, monkeypatch)
    good = saver.good()
    names = whole.writes_fail_on(monkeypatch, None)  # from here on every JSON write is counted

    saver.run(good)
    before = whole.json_files(saver.folder)
    assert len(names) >= 1, "no JSON write was seen: the module writes another way, and this test would see nothing"

    for call in range(1, len(names) + 1):
        names = whole.writes_fail_on(monkeypatch, call)

        if saver.raises_on_write:
            with pytest.raises((OSError, ETLError), match="disk full"):  # an ETL may raise its own error around the OSError
                saver.run(good)
            assert len(names) == call, names  # the run stopped at the write that failed
        elif saver.raises_on_write is False:
            saver.run(good)  # the step keeps the error to a log line and goes on
        else:
            try:
                saver.run(good)
            except OSError:
                pass  # the step raises for some of its writes and keeps the others: its files say what happened

        after = whole.json_files(saver.folder)
        for name, content in before.items():
            assert after.get(name) == content, f"write {call} ({names[call - 1]}) left {name} other than it was"
        for name in after.keys() - before.keys():
            json.loads(after[name])
        assert whole.temporary_files(tmp_path) == [], f"write {call} left a temporary file behind"


@pytest.mark.parametrize("key", sorted(set(BUILDERS) - THROUGH_STR - NO_REFUSED_DATA))
def test_data_that_cannot_be_encoded_leaves_the_previous_files_as_they_were(tmp_path, monkeypatch, key):
    """The error is raised (or logged, where the step only logs it), every file of the run before is still there as it was, and
    no temporary file is left behind."""
    saver = _saver(key, tmp_path, monkeypatch)
    assert saver.refused is not None, "the module writes a value json does not know through str: it is in THROUGH_STR"
    saver.run(saver.good())
    before = whole.json_files(saver.folder)

    if saver.raises_on_refused:
        with pytest.raises(TypeError):
            saver.run(saver.refused())
    else:
        saver.run(saver.refused())  # the step keeps the error to a log line and goes on

    after = whole.json_files(saver.folder)
    for name, content in before.items():
        assert after.get(name) == content, f"{name} was written up to the value json refused"
    assert whole.temporary_files(tmp_path) == []


@pytest.mark.parametrize("key", sorted(THROUGH_STR))
def test_what_json_does_not_know_is_written_as_its_text_as_before(tmp_path, monkeypatch, key):
    """The dump in place of these modules handed ``str`` to ``json.dump`` for a value it does not know: a datetime and a Path
    are their text in the file, and the helper is given ``str`` too (without it the run would fail there)."""
    saver = _saver(key, tmp_path, monkeypatch)
    assert saver.default == "str"

    saver.run(saver.good(when=STAMP, where=Path("nowhere")))

    joined = b"\n".join(whole.json_files(saver.folder).values())
    assert b'"when": "2026-12-06 06:00:00"' in joined, "a datetime is no longer written as its text"
    assert b'"where": "nowhere"' in joined, "a Path is no longer written as its text"
