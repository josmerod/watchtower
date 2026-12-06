"""The loads of Cursos go through the logger of the module, each line at the level of the word it begins with (T-422).

``courses_tab.py`` had a logger for its controllers; its six loaders said what they read through twenty-two ``print``
lines, and its stand-alone block through two more. They go out through that logger now. Each line keeps its words,
prefix included (``Info (Coursera): Loaded 2 courses.``), and goes out at the level its first word names: ``Info`` is
INFO, ``Warning`` WARNING, ``Error`` ERROR and ``DEBUG`` DEBUG. A line that begins with no word ("Attempted to load
all courses data.") goes out at DEBUG.

Every file of the tab is under the directory of the test (fixtures only: nothing under data/ is read or written), and
each case reads what the module's logger wrote and that nothing was printed. What an error line may say of a failed
request is T-410's (``test_log_types_app_and_utilities``). The stand-alone block under ``__main__`` cannot be run by
a test: the module is read as source for it.
"""

import ast
import json
import logging
import os
from pathlib import Path

import pandas as pd
import pytest

from src.web.dashboard.components import courses_tab
from Tests.web.dashboard import log_types_support as say

INFO, WARNING, ERROR, DEBUG = logging.INFO, logging.WARNING, logging.ERROR, logging.DEBUG

# The records the ETLs write, with their stamps; their addresses are made up for these tests (the host resolves to nothing)
COURSE = [{"title": "A course", "url": "https://example.invalid/c", "scraped_at": "2026-11-01T10:00:00Z", "first_detected_at": "2026-11-01T10:00:00Z"}]
TWO_COURSES = [*COURSE, {"title": "Another course", "url": "https://example.invalid/c2", "scraped_at": "2026-10-01T10:00:00Z", "first_detected_at": "2026-10-01T10:00:00Z"}]

# Each source of the tab: its file, the constant of the module that names it, its loader, the word its lines call it by, what its loaded line counts, and its records here
SOURCES = {
    "coursera": ("coursera_courses.json", "COURSERA_DATA_PATHS", courses_tab.load_coursera_data, "Coursera", "courses", TWO_COURSES),
    "udemy": ("udemy_courses.json", "UDEMY_DATA_PATH", courses_tab.load_udemy_data, "Udemy", "courses", TWO_COURSES),
    "linkedin_learning": ("linkedin_learning_courses.json", "LINKEDIN_LEARNING_DATA_PATH", courses_tab.load_linkedin_learning_data, "LinkedIn Learning", "courses", COURSE),
    "ms_skills": ("ms_applied_skills.json", "MS_APPLIED_SKILLS_DATA_PATH", courses_tab.load_ms_applied_skills_data, "MS Skills", "items", COURSE),
    "aws_skills": ("aws_skill_builder.json", "AWS_SKILL_BUILDER_DATA_PATH", courses_tab.load_aws_skill_builder_data, "AWS Skills", "items", COURSE),
    "gcp_skills": ("gcp_skills_boost.json", "GCP_SKILLS_BOOST_DATA_PATH", courses_tab.load_gcp_skills_boost_data, "GCP Skills", "items", COURSE),
}
# The order in which load_all_courses_data calls them
ORDER = ("coursera", "udemy", "linkedin_learning", "ms_skills", "aws_skills", "gcp_skills")
# The loaders that say so when their file is empty; LinkedIn Learning and the cloud catalogs say nothing
SAYS_EMPTY = ("coursera", "udemy")
# The four ways a file can be when its loader comes
STATES = ("loaded", "no file", "unreadable", "an empty file")


@pytest.fixture
def sources(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The files of the tab are under the directory of the test, and what the module keeps of a load starts empty: never data/."""
    for key, (name, constant, *_) in SOURCES.items():
        path = str(tmp_path / name)
        monkeypatch.setattr(courses_tab, constant, [path, str(tmp_path / "classcentral" / name)] if key == "coursera" else path)  # Coursera reads the second of its files only when the first is missing
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", dict.fromkeys(courses_tab.ALL_COURSES_DATA, pd.DataFrame()))
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", dict.fromkeys(courses_tab.COURSES_DATA_LOADED, True))
    monkeypatch.setattr(courses_tab, "_COURSES_LOADED_AT", 0.0)
    return tmp_path


def lay_out(state: str, key: str, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the file of ``key`` under the directory of the test the way ``state`` has it."""
    name = SOURCES[key][0]
    if state == "loaded":
        (root / name).write_text(json.dumps(SOURCES[key][5]), encoding="utf-8")
    elif state == "an empty file":
        (root / name).write_text("[]", encoding="utf-8")
    elif state == "unreadable":
        # The file is there, and pandas cannot read it (its empty frame is still what the loader fills in)
        monkeypatch.setattr(courses_tab, "file_exists", lambda path: True)
        monkeypatch.setattr(courses_tab, "pd", say.Broken(say.local_error(), {"DataFrame": pd.DataFrame}))


def lines_of(state: str, key: str, path: str) -> list[tuple[int, str]]:
    """What the loader of ``key`` writes when its file is the way ``state`` has it."""
    label, counted, records = SOURCES[key][3:]
    if state == "no file":
        if key == "coursera":
            return [(WARNING, f"Warning (Coursera): No data file found at any of: {courses_tab.COURSERA_DATA_PATHS}")]
        return [(WARNING, f"Warning ({label}): File not found at {os.path.abspath(path) if key == 'udemy' else path}")]
    line = {
        "loaded": (INFO, f"Info ({label}): Loaded {len(records)} {counted}."),
        "unreadable": (ERROR, f"Error ({label}): Failed to load or parse {path}. Error: KeyError: 'title'"),
        "an empty file": (INFO, f"Info ({label}): {path} was empty.") if key in SAYS_EMPTY else None,
    }[state]
    before = [(DEBUG, f"DEBUG (Udemy): Attempting to load from {path}")] if key == "udemy" else []  # Udemy alone says where it is about to read
    return [*before, *([line] if line else [])]


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("key", SOURCES)
def test_every_line_goes_out_through_the_logger_at_the_level_of_its_word(key: str, state: str, sources: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    lay_out(state, key, sources, monkeypatch)

    said, _ = say.what_was_said(courses_tab, SOURCES[key][2], caplog, capsys)

    assert said.lines == lines_of(state, key, str(sources / SOURCES[key][0]))
    assert said.printed == []  # the console of the dashboard's process gets none of it


def test_coursera_reads_its_second_file_without_a_word_about_the_first(sources: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """The catalog of Coursera comes from the second of its files when the first is missing, and no warning says that the first is not there."""
    second = Path(courses_tab.COURSERA_DATA_PATHS[1])
    second.parent.mkdir(parents=True)
    second.write_text(json.dumps(TWO_COURSES), encoding="utf-8")

    said, _ = say.what_was_said(courses_tab, courses_tab.load_coursera_data, caplog, capsys)

    assert said.lines == [(INFO, "Info (Coursera): Loaded 2 courses.")]
    assert said.printed == []


def test_the_line_of_the_whole_load_goes_out_at_debug(sources: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """"Attempted to load all courses data." begins with no word: DEBUG, after the six loaders."""
    said, _ = say.what_was_said(courses_tab, courses_tab.load_all_courses_data, caplog, capsys)

    assert said.lines == [*(lines_of("no file", key, str(sources / SOURCES[key][0]))[0] for key in ORDER), (DEBUG, "Attempted to load all courses data.")]
    assert said.printed == []


# --- The module itself ---


def test_the_module_keeps_its_logger_and_prints_nothing() -> None:
    """``logger = get_logger(__name__)`` at the module level, the way every module of the dashboard takes one, and no call to ``print`` is left.

    The source is read as a tree, so the block under ``__main__``, which no test can run, is read too.
    """
    tree = ast.parse(Path(courses_tab.__file__).read_text(encoding="utf-8"))

    taken = [node.value for node in tree.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "logger" for target in node.targets)]
    assert len(taken) == 1 and ast.unparse(taken[0]) == "get_logger(__name__)"
    assert courses_tab.logger is logging.getLogger(courses_tab.__name__)
    printed_at = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print"]
    assert printed_at == []
