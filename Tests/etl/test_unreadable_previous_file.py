"""A file of the run before that cannot be read whole ends the reading with an error, and nothing is written over it (T-496).

One table, ``READERS``: a row for every ETL under ``src/etl`` that reads the file of the run before to keep what the
source does not give again, and reads it through ``read_previous``. For each row and each way a file cannot be read
whole (cut where a run died, not text, not the shape the ETL writes, a record of another kind among the rest, or a
file that cannot be opened) the reading raises ``ETLError`` with one line at ERROR that says how, the file stays byte
for byte, and the folder holds the same names as before. A missing file is the first run: no error, the empty value,
and no line.

What the run does with the error is each ETL's own: the base class asks the stage again and ends the run with
``ETLError`` (as for Gumroad, T-493), and a plain module ends through the wrapper of its ``main()``. The whole-run
tests live with each ETL; this file proves the reading.

Fixtures only: every path is under tmp_path, and no source is asked.
"""

import importlib
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import pytest

import src.etl.base as etl_base
from src.config.settings import get_settings
from src.etl.games import games_tracker_common as common
from src.etl.previous_file import ENDS_HERE
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.models.spanish_public_aid import AidTerritory

CUT = b'[{"id": "kept", "title": "Kept from the run bef'  # cut where a run died while writing: not JSON
NOT_TEXT = b"\x1f\x8b\x08\x00" + bytes(20)  # the head of a compressed file: not UTF-8 text
HELD = {"list": b'{"kept": []}', "dict": b"[]"}  # JSON, and of the other kind: not the file of the ETL
WAYS = [
    pytest.param("cut", lambda what: f"JSONDecodeError: {what_the_decoder_says(CUT.decode())}", id="a-file-that-was-cut"),
    pytest.param("not-text", lambda what: f"UnicodeDecodeError: {what_the_decoder_refuses(NOT_TEXT)}", id="a-file-that-is-not-text"),
    pytest.param("shape", lambda what: f"ValueError: the file holds no {what}", id="a-file-that-holds-something-else"),
    pytest.param("record", lambda what: f"ValueError: the file holds no {what}", id="a-file-with-a-record-of-another-kind"),
]


def what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


def what_the_decoder_refuses(data: bytes) -> str:
    """What the decoder of UTF-8 says of ``data``, which is not text."""
    with pytest.raises(UnicodeDecodeError) as caught:
        data.decode("utf-8")
    return str(caught.value)


def a_stray_record(shape: str, each: str, under: str | None = None) -> bytes:
    """A file of the right kind at the top, with one record of another kind: a list holding a string among its records, a map
    of records holding a string, a map of stamps holding a list. Under ``under`` when the file keeps its records under a key."""
    if under is not None:
        return json.dumps({"metadata": {}, under: [{"id": "kept"}, "a string of another kind"]}).encode("utf-8")
    if shape == "list":
        return b'[{"id": "kept"}, "a string of another kind"]'
    if each == "dict":
        return b'{"kept": {}, "another": "a string of another kind"}'
    return b'{"kept": [], "another": "2026-12-09T00:00:00+00:00"}'


class Reader(NamedTuple):
    """A reading of the file of the run before.

    ``read`` is what the ETL does before it writes, as narrow as the reading itself; ``path`` is the file it reads;
    ``logger`` the name under which the ETL speaks; ``what`` the words of the line for a file of another shape;
    ``shape`` ``"list"`` or ``"dict"``; ``each`` ``"dict"`` or ``"str"``, the class of every record, or None when they are
    of more than one kind; ``context`` what the error carries besides its message; ``empty`` what a missing file gives,
    or None when the reading is not a pure reader (the first run of that ETL is proven by its own tests); ``under`` the key
    the file keeps its records under, when it does; ``which`` the name of the file in its line, when the ETL reads several.
    """

    id: str
    read: Callable[[], Any]
    path: Path
    logger: str
    what: str
    shape: str
    each: str | None
    context: dict[str, str]
    empty: Any
    under: str | None = None
    which: str | None = None


@pytest.fixture(autouse=True)
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The project root is ``tmp_path``: the settings of the base class and the helper of the plain modules answer it, so no
    ETL writes under the checkout's data/. No wait between the attempts of the base class."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    monkeypatch.setattr(etl_base.time, "sleep", lambda seconds: None)
    return tmp_path


# --- goldigging ---#


def pluralsight(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    module = importlib.import_module("src.etl.goldigging.goldigging_pluralsight_courses")
    etl = module.PluralsightETL()
    return Reader("pluralsight", etl._load_existing_courses, etl.output_dir / "pluralsight_courses.json", etl.logger.name, "list of courses", "list", "dict", {"etl_name": "pluralsight_courses", "phase": "load"}, [])


def gumroad(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    module = importlib.import_module("src.etl.goldigging.gumroad_scraper_etl")
    etl = module.GumroadScraperETL()
    return Reader("gumroad", etl._load_existing_data, etl.output_dir / "gumroad_free_products.json", etl.logger.name, "list of products", "list", None, {"etl_name": "gumroad_scraper", "phase": "load"}, [])  # no class for the records: the model refuses its own, record by record (T-493)


def coursera(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    module = importlib.import_module("src.etl.goldigging.goldigging_coursera_courses")
    monkeypatch.setattr(module, "get_project_root", lambda: str(root))
    monkeypatch.setattr(module, "ensure_directories", lambda directories: None)
    scraper = module.CourseraScraper()
    course = {"title": "A course of this run", "url": "https://example.invalid/courses/a-course", "scraped_at": "2026-12-09T00:00:00+00:00"}  # a made-up address
    return Reader("coursera", lambda: scraper.save_courses([course]), Path(scraper.courses_file), module.logger.name, "list of courses", "list", "dict", {}, None)  # the reading saves when it goes on: not a pure reader


# --- courses ---#


def linkedin_learning(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    module = importlib.import_module("src.etl.courses.linkedin_learning_etl")
    etl = module.LinkedInLearningETL(max_pages=1)
    return Reader("linkedin-learning", etl._load_existing_courses, etl.data_dir / "linkedin_learning_courses.json", etl.logger.name, "list of courses", "list", "dict", {"etl_name": "linkedin_learning", "phase": "load"}, [])


def aws_skill_builder(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    module = importlib.import_module("src.etl.courses.aws_skill_builder_etl")
    etl = module.AwsSkillBuilderETL(name="aws_test")
    return Reader("aws-skill-builder", etl._load_previous_records, etl.courses_file, module.logger.name, "list of courses", "list", "dict", {"etl_name": "aws_test", "phase": "transform"}, {})


def gcp_skills_boost(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    module = importlib.import_module("src.etl.courses.gcp_skills_boost_etl")
    etl = module.GcpSkillsBoostETL(name="gcp_test")
    return Reader("gcp-skills-boost", etl._load_detection_times, etl.courses_file, module.logger.name, "list of courses", "list", "dict", {"etl_name": "gcp_test", "phase": "transform"}, {})


def ms_applied_skills(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    """The ETL reads its file as it is built, and the reading is asked again here: it ends the building with the error before any run."""
    module = importlib.import_module("src.etl.courses.ms_applied_skills_etl")
    etl = module.MsAppliedSkillsETL()
    return Reader("ms-applied-skills", etl._load_previous_state, etl.output_file, module.logger.name, "list of credentials", "list", "dict", {"etl_name": "ms_applied_skills_etl"}, {})


# --- cinema, the events of València, opensource ---#


def cinema(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    module = importlib.import_module("src.etl.cinema.cinema_sessions_etl")
    etl = module.CinemaSessionsETL()
    return Reader("cinema", etl._previous_sessions, etl.output_file, etl.logger.name, "list of sessions", "list", "dict", {"etl_name": "cinema", "phase": "transform"}, {})


def valencia_events(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    module = importlib.import_module("src.etl.news.valencia_events_etl")
    etl = module.ValenciaEventsETL()
    return Reader("valencia-events", etl._previous_events, etl.output_dir / module.EVENTS_FILE, etl.logger.name, "list of events", "list", "dict", {"etl_name": "valencia_events", "phase": "transform"}, [])


def valencia_stamps(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    """The reading of the ETL's stamps, through the helper of its package: the ETL hands it its own logger."""
    module = importlib.import_module("src.etl.news.valencia_events_etl")
    stamps = importlib.import_module("src.etl.news.valencia_events.stamps")
    etl = module.ValenciaEventsETL()
    read = lambda: stamps.load_stamps(etl.output_dir / stamps.STAMPS_FILE, logger=etl.logger, etl_name=etl.name, phase="transform")
    return Reader("valencia-stamps", read, etl.output_dir / stamps.STAMPS_FILE, etl.logger.name, "state file of stamps", "dict", None, {"etl_name": "valencia_events", "phase": "transform"}, {})  # the values at the top are of three kinds: no class for them


def opensource_projects(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    module = importlib.import_module("src.etl.opensource.opensource_projects_etl")
    etl = module.OpenSourceProjectsETL(max_retries=0)
    return Reader("opensource-projects", etl._read_latest, etl.output_dir / "latest.json", etl.logger.name, "list of records", "list", None, {"etl_name": "open_source_intelligence", "phase": "extract"}, ({}, []))  # the file holds entries that are no record by design (T-164): no class for them


# --- the trackers of games, the registry of packages, the feeds that keep what a feed gave before ---#


TRACKERS = {  # the id of the row: the module of the tracker
    "eshop_jp_deals": "games_get_eshop_jp",
    "fanatical_deals": "games_get_fanatical",
    "ggdeals_bundles": "games_get_ggdeals_bundles",
    "gift_card_deals": "games_get_gift_cards",
    "isthereanydeal_deals": "games_get_isthereanydeal_api",
    "key_shop_deals": "games_get_key_shops",
}


def tracker(root: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> Reader:
    """One of the six trackers of games: each reads through the one helper of the package, by the name of its output."""
    module = importlib.import_module(f"src.etl.games.{script}")
    monkeypatch.setattr(common, "get_project_root", lambda: str(root))
    return Reader(module.OUTPUT_NAME, lambda: common.previous_records(module.OUTPUT_NAME), Path(common.tracker_paths(module.OUTPUT_NAME)), common.logger.name, "list of records", "list", "dict", {}, [])


def package_registry(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    """The rows of the registries that gave none in a run are kept from the latest file: it is read before the dated copy is written."""
    module = importlib.import_module("src.etl.expanded.package_registry_etl")
    etl = module.PackageRegistryETL(max_retries=0)
    latest = etl.output_dir / "packages_latest.json"
    return Reader("package-registry", lambda: etl._kept_rows([{"registry": "npm"}], latest), latest, etl.logger.name, "list of rows", "list", "dict", {"etl_name": "package_registry", "phase": "load"}, [])


def podcasts(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    """The episodes of a feed that gave none are kept through the helper of ``_feed``: the script hands it its own logger. A missing file is the first
    run, and the helper warns then that nothing was kept (T-438): that first run is proven where the helper is tested."""
    module = importlib.import_module("src.etl.news.news_get_podcasts")
    monkeypatch.setattr(module, "get_project_root", lambda: str(root))
    latest = Path(root, module.OUTPUT_DIR, module.LATEST_FILE)
    return Reader("podcasts", lambda: module.keep_missing_feeds([], ["A feed"]), latest, module.logger.name, "list of episodes", "list", "dict", {}, None)


def selfhosted(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    """The entries of a feed that gave nothing are kept through the helper of ``_feed``: the script hands it its own logger. A missing file is the first
    run, and the helper warns then that nothing was kept (T-438): that first run is proven where the helper is tested."""
    module = importlib.import_module("src.etl.news.news_get_selfhosted")
    monkeypatch.setattr(module, "get_project_root", lambda: str(root))
    latest = Path(root, module.OUTPUT_DIR, module.LATEST_FILE)
    return Reader("selfhosted", lambda: module.keep_missing_feeds([], {"A feed": "down"}), latest, module.logger.name, "list of entries", "list", "dict", {}, None)


MERGED = {  # the id of the row: the module of the script, the folder of its file under data/, the words of the line for a file of another shape, and whether its file is an envelope
    "cloud-updates": ("src.etl.news.news_get_cloud_updates", "cloud_updates", "list of entries", False),
    "spanish-tech": ("src.etl.news.news_get_spanish_tech", "news", "list of entries", False),
    "valencia-local": ("src.etl.news.news_get_valencia_local", "valencia_local", "list of entries", False),
    "lemmy": ("src.etl.news.news_get_lemmy", "news", "list of entries", False),
    "tldr": ("src.etl.news.news_get_tldr", "tldr", "list of articles", False),
    "security": ("src.etl.security.security_feeds_etl", "security", "list of items", True),
}


def merged(root: Path, monkeypatch: pytest.MonkeyPatch, id: str) -> Reader:
    """One of the six scripts that merge several feeds into one file (T-519): the entries of a feed that gave nothing are kept through the helper
    of ``_feed``, which the script hands its own logger; the security feed keeps them under ``items``, in an envelope. A missing file is the first
    run, and the helper warns then that nothing was kept (T-438): that first run is proven where each script is tested."""
    script, folder, what, envelope = MERGED[id]
    module = importlib.import_module(script)
    monkeypatch.setattr(module, "get_project_root", lambda: str(root))
    return Reader(id, lambda: module.keep_missing_feeds([], {"A feed": "down"}), Path(root, "data", folder, module.LATEST_FILE), module.logger.name, what, "dict" if envelope else "list", "dict", {}, None, under="items" if envelope else None)


def rss_feeds(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    """An ETL of the base class that merges several feeds into one file (T-519): ``load`` keeps the entries of a feed that gave nothing through the
    helper of ``_feed``, which the class hands its own logger, its name and the stage. A missing file is the first run, and the helper warns then
    that nothing was kept (T-438): that first run is proven where the ETL is tested."""
    module = importlib.import_module("src.etl.rss_feeds.rss_feed_etl")
    etl = module.RSSFeedETL()
    etl._missing = {"A feed": "down"}
    return Reader("rss-feeds", lambda: etl._keep_missing_feeds([]), etl.output_dir / module.LATEST_FILE, etl.logger.name, "list of entries", "list", "dict", {"etl_name": etl.name, "phase": "load"}, None)


def substack(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    """As ``rss_feeds``: the posts of a newsletter that gave nothing, kept by its slug."""
    module = importlib.import_module("src.etl.substack.substack_etl")
    etl = module.SubstackETL()
    etl._missing = {"A feed": "down"}
    return Reader("substack", lambda: etl._keep_missing_feeds([]), etl.output_dir / module.LATEST_FILE, etl.logger.name, "list of posts", "list", "dict", {"etl_name": etl.name, "phase": "load"}, None)


def fourchan_generals(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    """As ``rss_feeds``: the threads of a board that gave nothing, kept by board."""
    module = importlib.import_module("src.etl.fourchan.fourchan_generals_etl")
    etl = module.FourChanGeneralsETL()
    etl._missing = {"A board": "down"}
    return Reader("fourchan-generals", lambda: etl._keep_missing_boards([]), etl.output_dir / etl.LATEST_FILE, etl.logger.name, "list of threads", "list", "dict", {"etl_name": etl.name, "phase": "load"}, None)


# --- the shorts of a channel: the file keeps the ones the tab no longer lists ---#


def youtube_shorts(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    """The shorts the tab no longer lists are kept from the file of the channel, which a plain module finds from the root: the reading takes no path, so
    its folder is the module's own."""
    module = importlib.import_module("src.etl.youtube_shorts_etl")
    monkeypatch.setattr(module, "get_project_root", lambda: str(root))
    path = Path(root, "data", "youtube", module.get_channel_name(module.TARGET_CHANNEL_URL), "youtube_videos.json")
    return Reader("youtube-shorts", lambda: module.previous_videos(path), path, module.logger.name, "list of shorts", "list", "dict", {}, [])


# --- the first sightings, the map of models and the records of a portal: every file here is written again by the same run ---#


FIRST_SEEN = {  # the id of the row: the module whose load_first_seen keeps the first sighting of an item
    "trendshift-first-seen": "src.etl.github.trendshift_etl",
    "skills-first-seen": "src.etl.skills_mcp.common",
    "stl-first-seen": "src.etl.stl.common",
}


def first_seen(root: Path, monkeypatch: pytest.MonkeyPatch, id: str) -> Reader:
    """The first sighting of an item, read from the file of every ranking before the first is rewritten: a pure reader over the paths it
    is given. The ETL reads several files, so its line names the one that could not be read."""
    module = importlib.import_module(FIRST_SEEN[id])
    path = root / "one_latest.json"
    return Reader(id, lambda: module.load_first_seen([path]), path, module.logger.name, "list of records", "list", "dict", {}, {}, which=path.name)


def openrouter_seen_map(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    """The first sighting of a model, kept from the map the run writes again after its snapshot: the reading takes no path, so its folder is the root."""
    module = importlib.import_module("src.etl.benchmarks.openrouter_models_etl")
    monkeypatch.setattr(module, "get_data_dir", lambda: root)
    path = root / module.SEEN_MAP_FILE
    return Reader("openrouter-seen-map", module.load_seen_map, path, module.logger.name, "map of models", "dict", "str", {}, {})


def spanish_public_aid(root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    """The day a record was first seen is kept from the file the consumers read, which holds its records under ``items``: the base of the
    eight portals reads it in ``transform``, before anything is written."""
    module = importlib.import_module("src.etl.spanish_public_aid._portal_base")

    class OnePortal(module.PortalAidETL):
        portal, file_stem, territory, source_name = "one", "spanish_public_aid_one", AidTerritory.ESPANA, "One portal"

        def extract(self) -> list[dict[str, Any]]:
            return []

    etl = OnePortal()
    return Reader("spanish-public-aid", etl._previous_first_seen, etl.latest_file, etl.logger.name, "file of records", "dict", "dict", {"etl_name": etl.name, "phase": "transform"}, {}, under="items")


BUILDERS: dict[str, Callable[..., Reader]] = {
    "pluralsight": pluralsight,
    "gumroad": gumroad,
    "coursera": coursera,
    "linkedin-learning": linkedin_learning,
    "aws-skill-builder": aws_skill_builder,
    "gcp-skills-boost": gcp_skills_boost,
    "ms-applied-skills": ms_applied_skills,
    "cinema": cinema,
    "valencia-events": valencia_events,
    "valencia-stamps": valencia_stamps,
    "opensource-projects": opensource_projects,
    "eshop_jp_deals": lambda root, monkeypatch: tracker(root, monkeypatch, TRACKERS["eshop_jp_deals"]),
    "fanatical_deals": lambda root, monkeypatch: tracker(root, monkeypatch, TRACKERS["fanatical_deals"]),
    "ggdeals_bundles": lambda root, monkeypatch: tracker(root, monkeypatch, TRACKERS["ggdeals_bundles"]),
    "gift_card_deals": lambda root, monkeypatch: tracker(root, monkeypatch, TRACKERS["gift_card_deals"]),
    "isthereanydeal_deals": lambda root, monkeypatch: tracker(root, monkeypatch, TRACKERS["isthereanydeal_deals"]),
    "key_shop_deals": lambda root, monkeypatch: tracker(root, monkeypatch, TRACKERS["key_shop_deals"]),
    "package-registry": package_registry,
    "podcasts": podcasts,
    "selfhosted": selfhosted,
    "cloud-updates": lambda root, monkeypatch: merged(root, monkeypatch, "cloud-updates"),
    "spanish-tech": lambda root, monkeypatch: merged(root, monkeypatch, "spanish-tech"),
    "valencia-local": lambda root, monkeypatch: merged(root, monkeypatch, "valencia-local"),
    "lemmy": lambda root, monkeypatch: merged(root, monkeypatch, "lemmy"),
    "tldr": lambda root, monkeypatch: merged(root, monkeypatch, "tldr"),
    "security": lambda root, monkeypatch: merged(root, monkeypatch, "security"),
    "rss-feeds": rss_feeds,
    "substack": substack,
    "fourchan-generals": fourchan_generals,
    "youtube-shorts": youtube_shorts,
    "trendshift-first-seen": lambda root, monkeypatch: first_seen(root, monkeypatch, "trendshift-first-seen"),
    "skills-first-seen": lambda root, monkeypatch: first_seen(root, monkeypatch, "skills-first-seen"),
    "stl-first-seen": lambda root, monkeypatch: first_seen(root, monkeypatch, "stl-first-seen"),
    "openrouter-seen-map": openrouter_seen_map,
    "spanish-public-aid": spanish_public_aid,
}


def build(name: str, root: Path, monkeypatch: pytest.MonkeyPatch) -> Reader:
    return BUILDERS[name](root, monkeypatch)


def the_reason(reader: Reader, how: str) -> str:
    """The line of the day: the file, named when the ETL reads several, and how it could not be read."""
    which = f" ({reader.which})" if reader.which else ""
    return f"The file of the run before{which} could not be read whole ({how}): {ENDS_HERE}"


def said(caplog: pytest.LogCaptureFixture, logger: str) -> list[tuple[int, str]]:
    """What ``logger`` said at WARNING or above: level and message."""
    return [(record.levelno, record.getMessage()) for record in caplog.records if record.name == logger and record.levelno >= logging.WARNING]


@pytest.mark.parametrize("name", sorted(BUILDERS))
@pytest.mark.parametrize(("way", "how"), WAYS)
def test_a_file_of_the_run_before_that_cannot_be_read_whole_ends_its_reading_with_an_error(name: str, way: str, how: Callable[[str], str], root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The file is there and cannot be read whole: ``ETLError`` comes out of the reading, one line at ERROR says how, and neither
    the file nor its folder changes."""
    reader = build(name, root, monkeypatch)
    if way == "record" and reader.each is None:  # the records are of more than one kind, or the ETL refuses its own: no class to hold them to
        pytest.skip("no class given for the records")
    reader.path.parent.mkdir(parents=True, exist_ok=True)
    held = {"cut": CUT, "not-text": NOT_TEXT, "shape": HELD[reader.shape], "record": a_stray_record(reader.shape, reader.each, reader.under)}[way]
    reader.path.write_bytes(held)
    before = sorted(entry.name for entry in reader.path.parent.iterdir())

    with caplog.at_level(logging.WARNING, logger=reader.logger), pytest.raises(ETLError) as caught:
        reader.read()

    reason = the_reason(reader, how(reader.what))
    assert error_text(caught.value) == f"ETLError: {reason}" and caught.value.context == reader.context
    assert isinstance(caught.value.__cause__, (ValueError, OSError))
    assert said(caplog, reader.logger) == [(logging.ERROR, reason)]
    assert reader.path.read_bytes() == held  # byte for byte: not what the run read alone
    assert sorted(entry.name for entry in reader.path.parent.iterdir()) == before  # nothing was written next to it either


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_a_file_of_the_run_before_that_cannot_be_opened_ends_its_reading_the_same_way(name: str, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The file is there and the system refuses to open it: as a file that cannot be read whole, with the class of the error."""
    reader = build(name, root, monkeypatch)
    reader.path.parent.mkdir(parents=True, exist_ok=True)
    reader.path.write_bytes(b"[]")

    def refuses(this_path: Path, *args: object, **keywords: object) -> str:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_text", refuses)
    with caplog.at_level(logging.WARNING, logger=reader.logger), pytest.raises(ETLError) as caught:
        reader.read()

    reason = the_reason(reader, "PermissionError: denied")
    assert error_text(caught.value) == f"ETLError: {reason}" and caught.value.context == reader.context
    assert said(caplog, reader.logger) == [(logging.ERROR, reason)]


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_with_no_file_of_a_run_before_the_reading_is_the_first_run(name: str, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The file is missing, as before the first run: that is no error, and nothing loud is said."""
    reader = build(name, root, monkeypatch)
    assert not reader.path.exists()
    if reader.empty is None:  # the reading writes when it goes on: its first run is proven where the ETL is tested
        pytest.skip("not a pure reader")

    with caplog.at_level(logging.WARNING, logger=reader.logger):
        assert reader.read() == reader.empty

    assert said(caplog, reader.logger) == []
