"""What a run of the Microsoft skills watcher keeps under the events of the watcher (T-474).

Every run used to save the HTML of its first page there, under a name with the time, with a line at INFO; nothing read those
files. A page that loads leaves nothing there now. What a page that fails is, in this watcher: the run ends with an error,
either in the handler that closes the extraction (the browse page that does not load, the container that never appears) or on
an empty catalog (the page loaded and gave no skill). There, and only there, the HTML of the browse page is kept as the
evidence, under one fixed name that the next failure overwrites, and one WARNING names the file by its path from the root of
the project, never by an address.

A detail page that times out costs no dump: the run goes on and the skill carries its error. Nor does the last page of the
catalog, which has nothing more to read. Files already in the folder are not touched (T-476).

The doubles come from Tests/unit/ms_skills_watcher_support.py: never a real browser, never a request.
"""

import logging
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from src.watchers.ms_skills_watcher import MSAppliedSkillsWatcher
from Tests.unit.ms_skills_watcher_support import (
    HOST,
    KEY,
    KEYED_PAGE,
    LOGGER,
    NO_CARDS,
    ONE_CARD,
    Page,
    Playwright,
    every_line,
    extract,
    holds_the_class_alone,
    loads_the_container_alone,
    no_waits,
    page_refused,
    said,
    watcher,
)

__all__ = ["every_line"]  # the autouse fixture of the support module reaches this module by its import

# How the line names the dump: its path from the root of the project.
DUMP = "data/watchers/ms_applied_skills/events/debug/ms_skills_page_failed.html"

# Made up: what the browse page held when it failed. It names an address with a key, as a page can: the file keeps it, the
# line does not.
THE_FAILED_PAGE = f'<html><body><a href="{KEYED_PAGE}">made up</a></body></html>'


def dump_of(watcher: MSAppliedSkillsWatcher) -> Path:
    """The dump of the failed page, where the watcher keeps it."""
    return watcher.events_dir / "debug" / "ms_skills_page_failed.html"


def texts(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every message of the watcher's logger, at any level."""
    return [record.getMessage() for record in caplog.records if record.name == LOGGER]


def of_the_dump(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The messages of the watcher about keeping the HTML of a page, in the wording of today and in that of yesterday."""
    return [text for text in texts(caplog) if "kept as" in text or "Saved HTML" in text or "save HTML" in text]


def test_a_page_that_loads_and_has_no_next_page_leaves_no_file_and_no_line(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch, no_waits: None) -> None:
    """The catalog gives a skill and no next page: there is nothing more to read, and that is no failure."""
    page = Page(wait_for_selector=loads_the_container_alone, content=ONE_CARD)

    result = extract(watcher, monkeypatch, Playwright(page=page))

    assert result["skills_count"] == 1
    assert watcher.events_dir.is_dir(), "the events of the watcher exist, as they do before a run in production"
    assert not (watcher.events_dir / "debug").exists()
    assert of_the_dump(caplog) == []


def test_an_empty_catalog_keeps_the_html_of_the_page_and_says_so_once(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch) -> None:
    """The page loaded and gave no skill: the run ends with an error, and the page stays as the evidence."""
    page = Page(wait_for_selector=loads_the_container_alone, content=NO_CARDS)

    result = extract(watcher, monkeypatch, Playwright(page=page))

    assert result["error"] == "No Applied Skills found on any page"
    assert dump_of(watcher).read_text(encoding="utf-8") == NO_CARDS
    (record,) = said(caplog, logging.WARNING, "The browse page failed")
    assert record.getMessage() == f"The browse page failed; its HTML was kept as {DUMP}"
    assert of_the_dump(caplog) == [f"The browse page failed; its HTML was kept as {DUMP}"]


def test_a_browse_page_that_does_not_load_keeps_what_the_page_held(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch) -> None:
    """The handler that closes the extraction: the file holds the HTML the page gave, and the line names the file alone."""
    page = Page(goto=page_refused("Page.goto"), content=THE_FAILED_PAGE)

    result = extract(watcher, monkeypatch, Playwright(page=page))

    assert result["error"] == "RuntimeError"
    assert dump_of(watcher).read_text(encoding="utf-8") == THE_FAILED_PAGE
    (record,) = said(caplog, logging.WARNING, "The browse page failed")
    text = record.getMessage()
    assert HOST not in text and KEY not in text, text
    assert text == f"The browse page failed; its HTML was kept as {DUMP}"
    assert of_the_dump(caplog) == [text]


def test_a_detail_page_that_times_out_costs_no_dump(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch, no_waits: None) -> None:
    """The browse page loads, a page of a skill does not: the run goes on, the skill carries its error, nothing is kept."""
    asked: list[str] = []

    async def loads_once_then_times_out(url: str, **keywords: Any) -> None:
        asked.append(url)
        if len(asked) > 1:
            raise PlaywrightTimeoutError(f'Page.goto: Timeout 60000ms exceeded.\nnavigating to "{KEYED_PAGE}"')

    page = Page(wait_for_selector=loads_the_container_alone, content=ONE_CARD, goto=loads_once_then_times_out)

    result = extract(watcher, monkeypatch, Playwright(page=page))

    (skill,) = result["skills"]
    assert skill["error"] == "Timeout fetching details"
    assert not (watcher.events_dir / "debug").exists()
    assert of_the_dump(caplog) == []


def test_the_next_failure_overwrites_the_dump_and_the_files_already_there_stay(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two failures in a row, and a dump of an older run in the folder: one file of a fixed name, the old one untouched."""
    old = watcher.events_dir / "debug" / "ms_skills_page_20260101_000000.html"
    old.parent.mkdir(parents=True)
    old.write_text("Made up: the dump of an older run.", encoding="utf-8")

    first = extract(watcher, monkeypatch, Playwright(page=Page(wait_for_selector=loads_the_container_alone, content=NO_CARDS)))
    second = extract(watcher, monkeypatch, Playwright(page=Page(goto=page_refused("Page.goto"), content=THE_FAILED_PAGE)))

    assert first["error"] == "No Applied Skills found on any page" and second["error"] == "RuntimeError"
    assert dump_of(watcher).read_text(encoding="utf-8") == THE_FAILED_PAGE
    assert old.read_text(encoding="utf-8") == "Made up: the dump of an older run."
    assert sorted(path.name for path in old.parent.iterdir()) == ["ms_skills_page_20260101_000000.html", "ms_skills_page_failed.html"]
    assert of_the_dump(caplog) == [f"The browse page failed; its HTML was kept as {DUMP}"] * 2


def test_a_page_that_has_nothing_to_give_leaves_no_file_and_one_line(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch) -> None:
    """The run fails and the page itself cannot be read: no file, and one line that names the file and the class of the error."""
    lost = page_refused("Page.content")
    page = Page(goto=page_refused("Page.goto"), content=lost)

    result = extract(watcher, monkeypatch, Playwright(page=page))

    assert result["error"] == "RuntimeError"
    assert not (watcher.events_dir / "debug").exists()
    (record,) = said(caplog, logging.WARNING, "The browse page failed")
    text = holds_the_class_alone(record, lost)
    assert text == f"The browse page failed and its HTML could not be kept as {DUMP}: RuntimeError"
    assert of_the_dump(caplog) == [text]


def test_a_dump_that_cannot_be_written_leaves_no_file_and_one_line(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch) -> None:
    """The file system refuses, with an error whose message carries an address: no file, and one line that says the class."""
    failure = page_refused("Path.write_text")

    def refuses(this_path: Path, *args: Any, **keywords: Any) -> int:
        raise failure

    monkeypatch.setattr(Path, "write_text", refuses)
    page = Page(wait_for_selector=loads_the_container_alone, content=NO_CARDS)

    result = extract(watcher, monkeypatch, Playwright(page=page))

    assert result["error"] == "No Applied Skills found on any page"
    assert not dump_of(watcher).exists()
    (record,) = said(caplog, logging.WARNING, "The browse page failed")
    text = holds_the_class_alone(record, failure)
    assert text == f"The browse page failed and its HTML could not be kept as {DUMP}: RuntimeError"
    assert of_the_dump(caplog) == [text]
