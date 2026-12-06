"""Every JSON file of the news ETLs is written whole or not at all (T-391).

The guard under ``Tests/unit/test_news_json_written_whole.py`` reads the source of each module; these run them. ``MODULES`` drives
each module to its JSON writes with nothing asked of the network: what the module reads is replaced by the records of the test, so
the files it writes are known. Three things are pinned:

  - the text: every JSON file of a run is what ``write_json_whole`` writes, two-space indent, UTF-8 and the non-ASCII kept;
  - a disk that fails under a JSON write: the writes before it are whole, the failing one and those after it leave the previous
    files as they were, and no temporary file stays (until T-391 the failing one left the start of its text in place of the file);
  - data that cannot be encoded after its first record: the same, through the pipeline of the module.

No test touches the network. No test reads or writes a real ``data/``: the project root of each module is a folder of ``tmp_path``.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import socket
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests

from src.utils import file_system

TITLE = "Una niña — café y 木 🧠"
REAL_DUMP = json.dump
PREVIOUS = b'[{"title": "yesterday"}]'


def _records(day: str) -> list[dict[str, Any]]:
    """Two records of a run of ``day``, with the fields the CSV copies of the modules read."""
    return [
        {
            "title": f"{day} {index}: {TITLE}",
            "url": f"https://example.invalid/{day}/{index}",
            "link": f"https://example.invalid/{day}/{index}",
            "source": "example",
            "published_at": "2026-12-05T10:00:00+00:00",
            "summary": "A summary",
            "categories": ["a", "b"],
            "metadata": {
                "api_source": "rss",
                "processed_at": "2026-12-05T12:00:00+00:00",
                "article_id": f"{day}-{index}",
                "author": "An author",
                "tags": [],
                "feed_source": "https://example.invalid/feed",
                "points": index,
                "comments_count": 2 * index,
                "comments_url": "https://example.invalid/c",
            },
        }
        for index in (1, 2)
    ]


def _answers(*names: str) -> Callable:
    """Replace each named function of the module by one that answers the records of the run, whatever it is asked."""

    def prepare(etl: Any, records: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
        for name in names:
            monkeypatch.setattr(etl, name, lambda *args, **kwargs: list(records["now"]))

    return prepare


def _pass(function: str) -> Callable:
    """Call ``function`` of the module with the records of the run."""

    def go(etl: Any, root: Path, records: dict[str, Any]) -> None:
        getattr(etl, function)(list(records["now"]))

    return go


def _main(etl: Any, root: Path, records: dict[str, Any]) -> None:
    etl.main()


def _meneame(etl: Any, records: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Both feeds of Meneame answered something; each is saved as the records of the run."""
    monkeypatch.setattr(etl, "get_meneame_articles", lambda *args, **kwargs: {feed: [object()] for feed in ("general", "tecnologia")})
    monkeypatch.setattr(etl, "process_meneame_articles", lambda *args, **kwargs: list(records["now"]))


def _uneed(etl: Any, records: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """The browser read two products; they are saved as the records of the run."""
    monkeypatch.setattr(etl, "UneedScraper", lambda: SimpleNamespace(scrape=lambda **kwargs: [object(), object()], page_html=""))
    monkeypatch.setattr(etl, "process_data", lambda *args, **kwargs: list(records["now"]))


def _save_data(function: str, folder: str, source_name: str | None = None) -> Callable:
    """Call ``save_data(records, output_dir[, source_name])`` as the module's ``main`` does, under the root of the test."""

    def go(etl: Any, root: Path, records: dict[str, Any]) -> None:
        if source_name is None:
            getattr(etl, function)(list(records["now"]), str(root / folder))
        else:
            getattr(etl, function)(list(records["now"]), str(root / folder), source_name=source_name)

    return go


def _reddit(etl: Any, records: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """The checkpoint of Reddit is resolved when the module is imported: it is moved under the root of the test, though ``main`` does not run."""
    monkeypatch.setattr(etl, "STATE_FILE", str(Path(etl.get_project_root()) / "data" / "reddit_unified" / "etl_state.json"))


def _save_reddit(etl: Any, root: Path, records: dict[str, Any]) -> None:
    """A run where every group gave both records of the run."""
    etl.save_reddit_data({name: [dict(post, category=config["category"]) for post in records["now"]] for name, config in etl.SUBREDDITS_CONFIG.items()})


def _reddit_count(etl: Any) -> int:
    """One dated copy and one latest file per group, for the combined file and per category, each written whole."""
    categories = {config["category"] for config in etl.SUBREDDITS_CONFIG.values()}
    return 2 * (len(etl.SUBREDDITS_CONFIG) + 1 + len(categories))


class _Module:
    """One ETL: how to get it to its JSON writes without the network, how many they are, and how many JSON files a run leaves."""

    def __init__(
        self,
        name: str,
        *,
        read: list[str] | Callable | None = None,
        save: str | None = None,
        go: Callable = _main,
        writes: int | Callable[[Any], int],
        files: int | Callable[[Any], int],
    ) -> None:
        self.name = name.rsplit(".", 1)[-1]
        self.path = name
        self.read = _answers(*read) if isinstance(read, list) else read
        self.save, self.go, self.writes, self.files = save, go, writes, files

    def load(self, monkeypatch: pytest.MonkeyPatch, root: Path, records: dict[str, Any]) -> Any:
        """The module, with every path it resolves under ``root`` and what it reads replaced."""
        etl = importlib.import_module(self.path)
        monkeypatch.setattr(etl, "get_project_root", lambda: str(root))
        monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", root)
        if self.read is not None:
            self.read(etl, records, monkeypatch)
        return etl

    def run(self, etl: Any, root: Path, records: dict[str, Any]) -> Any:
        return _pass(self.save)(etl, root, records) if self.save else self.go(etl, root, records)

    def count(self, etl: Any) -> tuple[int, int]:
        """The JSON writes of a run and the JSON files it leaves, which are the same number: each write is a file."""
        return (self.writes(etl) if callable(self.writes) else self.writes), (self.files(etl) if callable(self.files) else self.files)


MODULES = [
    _Module("src.etl.news.news_get_arstechnica", save="save_arstechnica", writes=2, files=2),
    _Module("src.etl.news.news_get_azure_blog", save="save_azure_blog_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_bensbites", read=["fetch_feed", "process_entries"], writes=1, files=1),
    _Module("src.etl.news.news_get_changelog", read=["get_changelog_articles"], writes=1, files=1),
    _Module("src.etl.news.news_get_devto", read=["get_devto_articles"], writes=1, files=1),
    _Module("src.etl.news.news_get_futuretools", save="save_futuretools_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_genai_medium", read=["get_medium_genai_data", "process_medium_articles"], writes=1, files=1),
    _Module("src.etl.news.news_get_gooddevs", read=["get_gooddevs_articles", "process_gooddevs_articles"], writes=2, files=2),
    _Module("src.etl.news.news_get_google_ai_blog", save="save_google_ai_blog", writes=2, files=2),
    _Module("src.etl.news.news_get_hackernews_ask", go=_save_data("save_data", "data/hackernews_ask"), writes=2, files=2),
    _Module("src.etl.news.news_get_hn_frontpage", save="save_hn_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_indiehackers", save="save_posts", writes=1, files=1),
    _Module("src.etl.news.news_get_infoq", read=["get_infoq_articles"], writes=1, files=1),
    _Module("src.etl.news.news_get_kdnuggets", read=["get_kdnuggets_data", "process_kdnuggets_articles"], writes=2, files=2),
    _Module("src.etl.news.news_get_lemmy", save="save_lemmy_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_lobsters", save="save_lobsters", writes=2, files=2),
    _Module("src.etl.news.news_get_medium", save="save_medium_articles", writes=1, files=1),
    _Module("src.etl.news.news_get_meneame", read=_meneame, writes=4, files=4),
    _Module("src.etl.news.news_get_mit_techreview", save="save_mit_techreview_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_newsapi", go=_save_data("save_data", "data/raw/newsapi", "newsapi"), writes=2, files=2),
    _Module("src.etl.news.news_get_phoronix", save="save_phoronix_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_podcasts", read=["get_podcast_episodes", "process_podcast_episodes"], writes=2, files=2),
    _Module("src.etl.news.news_get_producthunt_radar", save="save_producthunt_entries", writes=2, files=2),
    _Module("src.etl.news.reddit_unified_etl", read=_reddit, go=_save_reddit, writes=_reddit_count, files=_reddit_count),
    _Module("src.etl.news.news_get_selfhosted", save="save_selfhosted_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_spanish_tech", save="save_entries", writes=1, files=1),
    _Module("src.etl.news.news_get_sth", save="save_servethehome_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_thenewstack", read=["get_thenewstack_articles"], writes=1, files=1),
    _Module("src.etl.news.news_get_tldr", read=["get_tldr_articles"], writes=1, files=1),
    _Module("src.etl.news.news_get_uneed", read=_uneed, writes=2, files=2),
    _Module("src.etl.news.news_get_unraid_forums", save="save_unraid_forums_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_verge_ai", save="save_verge_ai_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_wired", save="save_wired_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_xataka", save="save_xataka_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_ycombinator", read=["get_ycombinator_data", "process_ycombinator_articles"], writes=1, files=1),
    _Module("src.etl.news.xteink_firmware_etl", save="save_firmware_releases", writes=2, files=2),
    # The four of news that wrote whole through a copy of their own until T-392 (2), and call the helper now
    _Module("src.etl.news.news_get_cloud_updates", save="save_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_techcrunch", save="save_techcrunch_entries", writes=2, files=2),
    _Module("src.etl.news.news_get_valencia_local", save="save_entries", writes=1, files=1),
    _Module("src.etl.news.news_get_venturebeat", save="save_venturebeat_entries", writes=2, files=2),
    # Not of news: the two JSON writes of the games module that T-391 names, through its save function
    _Module("src.etl.games.games_get_humblebundles", save="save_humblebundle_bundles", writes=1, files=1),
]
assert len({module.name for module in MODULES}) == len(MODULES) == 41


def _by_name(module: _Module) -> str:
    return module.name


def _json_files(root: Path) -> dict[str, str]:
    """Every JSON file under the root, by path and text."""
    return {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8") for path in sorted(root.rglob("*.json"))}


class _Disk:
    """A disk that gets full under the JSON write number ``writes_before + 1``, once the start of its text is out."""

    def __init__(self, writes_before: int) -> None:
        self.writes_before, self.attempts = writes_before, 0

    def dump(self, data: object, file: object, **kwargs: object) -> None:
        self.attempts += 1
        if self.attempts <= self.writes_before:
            REAL_DUMP(data, file, **kwargs)  # type: ignore[arg-type]
            return
        file.write("[{")  # type: ignore[attr-defined]
        raise OSError(28, "No space left on device")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("these tests never touch the network")

    monkeypatch.setattr(requests, "get", refused)
    monkeypatch.setattr(requests.Session, "request", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.mark.parametrize("module", MODULES, ids=_by_name)
def test_a_run_writes_every_json_file_as_write_json_whole_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: _Module) -> None:
    """The text of every JSON file is the helper's: two-space indent, UTF-8, the non-ASCII kept as it is, and nothing after the last bracket.

    The bytes change where they differed from that: seven modules of news wrote with the default of ``json.dump``, which escapes
    every character outside ASCII (three of them in the encoding of the machine), NewsAPI indented by four, and so did the Humble
    Bundle file. The others wrote exactly this text already.
    """
    records = {"now": _records("hoy")}
    etl = module.load(monkeypatch, tmp_path, records)

    module.run(etl, tmp_path, records)

    written = _json_files(tmp_path)
    assert len(written) == module.count(etl)[1]
    for path, text in written.items():
        assert text == json.dumps(json.loads(text), indent=2, ensure_ascii=False), path
        assert TITLE in text and "\\u" not in text, path
        (first, second) = json.loads(text)[:2]
        assert (first["title"], second["title"]) == (f"hoy 1: {TITLE}", f"hoy 2: {TITLE}"), path
    assert not list(tmp_path.rglob("*.tmp"))


@pytest.mark.parametrize("module", MODULES, ids=_by_name)
def test_a_json_write_that_fails_halfway_leaves_no_half_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: _Module) -> None:
    """A good run first, so the folder holds what the ETL itself writes; then a run with the disk full under its first JSON write,
    under its second and under its last.

    ``open(path, "w")`` empties a file before the first byte of its new text is there: until T-391 the write that failed left ``[{``
    in place of the file it was writing, and the run ended with an error over a file the dashboard could no longer read. Now the
    writes before the failing one are whole, the failing one and those after it leave the previous files as they were, the run stops
    there (the error is raised, or logged where the module logs its failed save), and no temporary file stays.
    """
    writes = module.count(importlib.import_module(module.path))[0]
    assert writes >= 1
    for failing in sorted({index for index in (0, 1, writes - 1) if index < writes}):
        root = tmp_path / f"full under write {failing}"
        records = {"now": _records("ayer")}
        etl = module.load(monkeypatch, root, records)
        module.run(etl, root, records)  # a good run
        before = _json_files(root)
        assert len(before) == module.count(etl)[1]

        records["now"] = _records("hoy")
        disk = _Disk(writes_before=failing)
        with monkeypatch.context() as full_disk:  # only for this run: the good run of the next turn writes with the real dump
            full_disk.setattr(json, "dump", disk.dump)
            with contextlib.suppress(OSError):
                module.run(etl, root, records)

        after = _json_files(root)
        assert disk.attempts == failing + 1  # the run stopped at the failed write
        assert before.keys() <= after.keys()  # no previous file is gone
        for path, text in after.items():
            assert _parses(text), f"half a file where the previous one was: {path}: {text[:40]!r}"
        assert not list(root.rglob("*.tmp"))
        changed = {path for path in after if before.get(path) != after[path]}
        assert len(changed) == failing and all("hoy" in after[path] for path in changed), (failing, sorted(changed))


def _parses(text: str) -> bool:
    try:
        return isinstance(json.loads(text), list)
    except ValueError:
        return False


@pytest.mark.parametrize(
    ("name", "gives", "reads", "previous"),
    [
        ("news_get_changelog", "get_changelog_articles", [], "data/changelog/changelog_news.json"),
        ("news_get_gooddevs", "process_gooddevs_articles", ["get_gooddevs_articles"], "data/gooddevs/gooddevs_latest.json"),
    ],
    ids=["changelog", "gooddevs, dated copy first"],
)
def test_data_that_cannot_be_encoded_after_its_first_record_keeps_the_previous_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, gives: str, reads: list[str], previous: str
) -> None:
    """No faked disk here: the record after the first holds a value ``json`` cannot write, and the module's own ``main`` runs.

    The dump writes the first record whole and fails on the second. Until T-391 the previous file had been emptied by then and held
    that first record alone.
    """
    root = tmp_path / name
    etl = importlib.import_module(f"src.etl.news.{name}")
    monkeypatch.setattr(etl, "get_project_root", lambda: str(root))
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", root)
    monkeypatch.setattr(etl, gives, lambda *args, **kwargs: [{"title": "first"}, {"title": {1, 2}}])
    for other in reads:
        monkeypatch.setattr(etl, other, lambda *args, **kwargs: [object(), object()])
    kept = root / previous
    kept.parent.mkdir(parents=True)
    kept.write_bytes(PREVIOUS)

    with pytest.raises(TypeError):
        etl.main()

    assert kept.read_bytes() == PREVIOUS
    assert not list(root.rglob("*.tmp"))
    assert [path.name for path in kept.parent.glob("*.json")] == [kept.name]  # no dated copy, and nothing half where the previous file is


def test_the_checkpoint_of_reddit_is_written_whole_and_stays_whole_when_the_write_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The checkpoint is not an output, but it was dumped onto the previous file like the rest (T-391): no reader of the dashboard
    sees it, only the next run, which on a file it cannot read starts from an empty checkpoint (``load_state`` logs it).

    It goes through ``write_json_whole`` now. A failed write is still logged by ``save_state``, never raised.
    """
    etl = importlib.import_module("src.etl.news.reddit_unified_etl")
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)
    state = tmp_path / "data" / "reddit_unified" / "etl_state.json"
    state.parent.mkdir(parents=True)
    monkeypatch.setattr(etl, "STATE_FILE", str(state))
    state.write_text(json.dumps({"hypeurls": "t3_last_good"}, indent=2), encoding="utf-8")

    with monkeypatch.context() as full_disk:
        full_disk.setattr(json, "dump", _Disk(writes_before=0).dump)
        etl.save_state({"hypeurls": "t3_new"})

    assert json.loads(state.read_text(encoding="utf-8")) == {"hypeurls": "t3_last_good"}  # the checkpoint of the last good run
    assert not list(state.parent.glob("*.tmp"))

    etl.save_state({"hypeurls": "t3_new", "nota": "Una niña"})
    assert state.read_text(encoding="utf-8") == json.dumps({"hypeurls": "t3_new", "nota": "Una niña"}, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    pytest.main([__file__])
