"""The LinkedIn Learning subtab of the Learning tab (T-124).

``linkedin_learning_etl.py`` scrapes Class Central's provider page and writes ``linkedin_learning_courses.json``
under ``data/linkedin_learning/``. Until this subtab nothing read it, so the ETL stayed out of the orchestrator.
Fixtures only: the loader reads a file written under tmp_path, never data/; the in-memory catalog is stubbed.
"""

import json
import logging
import time
from datetime import datetime

import dash_bootstrap_components as dbc
import pandas as pd
import pytest
from dash import Dash

from src.config.settings import get_settings
from src.etl.courses.linkedin_learning_etl import LinkedInLearningETL
from src.models.course import LinkedInLearningCourseModel
from src.web.dashboard.components import courses_tab

PREFIX = "linkedin-learning"
TAB_ID = "tab-linkedin-learning"
# A file the ETL wrote before T-409: ``scraped_at`` as str(utc_now()), a space between date and time, microseconds, no
# zone. The loader reads it as it reads the stamps with their zone that the model writes now.
NEWER = "2026-12-01 12:41:17.543910"
MIDDAY = "2026-12-01 12:38:02.1"
OLDER = "2026-12-01 12:36:33.663927"

# Shaped like linkedin_learning_courses.json: every field of LinkedInLearningCourseModel, as the ETL writes it.
def _record(title, url, *, subject="Microsoft Excel", duration="1 hour 35 minutes", rating=5.0, is_free=False, description="Learn to build ads.", scraped_at=NEWER):
    return {
        "id": f"id-{url}",
        "created_at": scraped_at,
        "updated_at": scraped_at,
        "duplicate_group_id": None,
        "is_duplicate": False,
        "quality_score": 72.7,
        "title": title,
        "url": url,
        "provider": "LinkedIn Learning",
        "description": description,
        "instructor": None,
        "duration": duration,
        "level": None,
        "subject": subject,
        "rating": rating,
        "rating_count": None,
        "is_free": is_free,
        "published_date": None,
        "scraped_at": scraped_at,
        "language": "English",
        "category": None,
        "subcategory": None,
        "institution": None,
    }


COURSES = [
    _record("Advanced Facebook Advertising", "https://www.classcentral.com/course/linkedin-learning-advanced-facebook-advertising-29385", scraped_at=MIDDAY),
    _record("Python for Data Analysis", "https://www.classcentral.com/course/linkedin-learning-python-for-data-analysis-1", subject="Python", duration="33 minutes", rating=3.0, is_free=True, description="Pandas from scratch.", scraped_at=NEWER),
    _record("Excel: Advanced Formulas and Functions", "https://www.classcentral.com/course/linkedin-learning-excel-advanced-formulas-2", duration="2-3 hours", rating=None, scraped_at=OLDER),
]


def _load(monkeypatch, tmp_path, records, content=None):
    """Run the loader on a file under tmp_path and return what it stored for the subtab."""
    path = tmp_path / "linkedin_learning_courses.json"
    path.write_text(content if content is not None else json.dumps(records), encoding="utf-8")
    monkeypatch.setattr(courses_tab, "LINKEDIN_LEARNING_DATA_PATH", str(path))
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", {})
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", {})
    courses_tab.load_linkedin_learning_data()
    return courses_tab.ALL_COURSES_DATA["linkedin_learning"]


KEYS = ("coursera", "udemy", "linkedin_learning", "ms_skills", "aws_skills", "gcp_skills")


def _stub(monkeypatch, frame):
    """Keep every catalog in memory, LinkedIn Learning holding ``frame``: data/ is never read."""
    data = dict.fromkeys(KEYS, pd.DataFrame()) | {"linkedin_learning": frame}
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", data)
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", dict.fromkeys(data, True))
    monkeypatch.setattr(courses_tab, "_COURSES_LOADED_AT", time.time())
    monkeypatch.setattr(courses_tab, "load_all_courses_data", lambda: None)


def _walk(component):
    """Yield every node of a component tree, strings included."""
    yield component
    children = getattr(component, "children", None)
    if children is None:
        return
    for child in children if isinstance(children, (list, tuple)) else [children]:
        if isinstance(child, str) or hasattr(child, "children") or hasattr(child, "id"):
            yield from _walk(child)


def _tab(layout, tab_id):
    return next(node for node in _walk(layout) if isinstance(node, dbc.Tab) and node.tab_id == tab_id)


def _texts(node) -> list[str]:
    return [text for text in _walk(node) if isinstance(text, str)]


# --- The loader -------------------------------------------------------------------------
def test_the_loader_reads_the_etl_file_newest_seen_first(monkeypatch, tmp_path):
    frame = _load(monkeypatch, tmp_path, COURSES)  # the file lists them midday, newer, older

    assert frame["title"].tolist() == ["Python for Data Analysis", "Advanced Facebook Advertising", "Excel: Advanced Formulas and Functions"]
    assert frame["duration_es"].tolist() == ["33 min", "1 h 35 min", "2-3 h"]
    assert frame["rating_stars"].tolist() == ["★★★☆☆", "★★★★★", "N/A"]
    assert frame["is_free"].tolist() == [True, False, False]
    assert courses_tab.COURSES_DATA_LOADED["linkedin_learning"] is True


def test_a_missing_file_marks_the_attempt_so_the_tab_does_not_reload_in_a_loop(monkeypatch, tmp_path):
    monkeypatch.setattr(courses_tab, "LINKEDIN_LEARNING_DATA_PATH", str(tmp_path / "nowhere.json"))
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", {})
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", {})

    courses_tab.load_linkedin_learning_data()

    assert courses_tab.ALL_COURSES_DATA["linkedin_learning"].empty
    assert courses_tab.COURSES_DATA_LOADED["linkedin_learning"] is True


@pytest.mark.parametrize("content", ["{ not json", "{}", "[]", "null"])
def test_a_file_that_holds_no_catalog_marks_the_attempt_too(monkeypatch, tmp_path, content):
    frame = _load(monkeypatch, tmp_path, [], content=content)

    assert frame.empty
    assert courses_tab.COURSES_DATA_LOADED["linkedin_learning"] is True


def test_a_catalog_written_before_a_column_existed_still_loads(monkeypatch, tmp_path):
    frame = _load(monkeypatch, tmp_path, [{"title": "Only a title", "url": "https://www.classcentral.com/course/x"}])

    assert frame["title"].tolist() == ["Only a title"]
    assert frame["rating_stars"].tolist() == ["N/A"] and frame["duration_es"].tolist() == ["N/A"]
    assert frame["is_free"].tolist() == [False]


# --- The order of the catalog, by the stamp of when a course was last seen ------------------
def _through_the_etl(monkeypatch, tmp_path, *runs):
    """Write the file with the real ETL, one ``load`` per run of (title, url, stamp) triples, then read it with the loader.

    Returns the courses as the ETL wrote them, and the titles as the loader shows them. The ETL writes under tmp_path:
    BaseETL creates its folders under the project root as soon as it is built (T-218).
    """
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    etl = LinkedInLearningETL(max_pages=1)
    etl.data_dir = tmp_path / "linkedin_learning"
    etl.output_dir = etl.data_dir / "output"
    etl.data_dir.mkdir(parents=True, exist_ok=True)
    etl.output_dir.mkdir(parents=True, exist_ok=True)
    for run in runs:
        etl.load([LinkedInLearningCourseModel(title=title, url=url, scraped_at=datetime.fromisoformat(stamp)) for title, url, stamp in run])
    path = etl.data_dir / "linkedin_learning_courses.json"
    written = json.loads(path.read_text(encoding="utf-8"))
    monkeypatch.setattr(courses_tab, "LINKEDIN_LEARNING_DATA_PATH", str(path))
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", {})
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", {})
    courses_tab.load_linkedin_learning_data()
    return written, courses_tab.ALL_COURSES_DATA["linkedin_learning"]["title"].tolist()


def test_what_the_etl_writes_is_the_order_the_loader_shows(monkeypatch, tmp_path):
    """End to end over the file, in two runs: a course seen again carries its new stamp and moves up, and the loader keeps the order of the file.

    The stamp is when the course was last seen, written by the model with its zone (T-409): ``T`` between date and time,
    the fraction of a second when it is not zero, and ``+00:00``. The loader reads a file of before, without the zone, alike.
    """
    seen = [("Course A", "https://example.test/a", "2026-12-01 08:00:00.000001"), ("Course B", "https://example.test/b", "2026-12-02 09:30:00")]
    again = [("Course A", "https://example.test/a", "2026-12-05 12:00:00"), ("Course C", "https://example.test/c", "2026-12-05 12:00:05.5")]

    written, shown = _through_the_etl(monkeypatch, tmp_path, seen, again)

    assert [course["title"] for course in written] == shown == ["Course C", "Course A", "Course B"]
    assert [course["scraped_at"] for course in written] == ["2026-12-05T12:00:05.500000+00:00", "2026-12-05T12:00:00+00:00", "2026-12-02T09:30:00+00:00"], [course["scraped_at"] for course in written]


@pytest.mark.parametrize("stamp", [None, "", "not a stamp"])
def test_a_stamp_nobody_reads_goes_last_and_nothing_fails(monkeypatch, tmp_path, stamp):
    """The promise of the comment for the files the ETL writes: a stamp that cannot be read is no error, and the course goes last."""
    records = [_record("Unreadable", "https://example.test/unreadable", scraped_at=stamp), _record("Older", "https://example.test/older", scraped_at=OLDER), _record("Newer", "https://example.test/newer", scraped_at=NEWER)]

    frame = _load(monkeypatch, tmp_path, records)

    assert frame["title"].tolist() == ["Newer", "Older", "Unreadable"]


def test_a_stamp_with_its_zone_next_to_one_without_is_read_at_that_zone(monkeypatch, tmp_path):
    """The sort never fails on a stamp: one that names its zone is taken at it, one nobody reads goes last, and the rest keep their instants.

    pandas refuses a column where the two meet ("Mixed timezones detected"), whatever ``errors`` says. Until the sort passed
    ``utc=True`` the loader raised on it, before there was a frame, and took the courses after it down with it.
    """
    records = [
        _record("A stamp nobody reads", "https://example.test/unreadable", scraped_at="yesterday"),
        _record("Seen the day before", "https://example.test/before", scraped_at="2026-12-01 08:00:00"),
        _record("Seen at two in Berlin", "https://example.test/berlin", scraped_at="2026-12-05T14:00:00+02:00"),
        _record("Seen at noon UTC", "https://example.test/noon", scraped_at="2026-12-05 12:00:00.000001"),
        _record("Seen at nine UTC", "https://example.test/zulu", scraped_at="2026-12-06T09:00:00Z"),
    ]

    frame = _load(monkeypatch, tmp_path, records)

    assert frame["title"].tolist() == ["Seen at nine UTC", "Seen at noon UTC", "Seen at two in Berlin", "Seen the day before", "A stamp nobody reads"]


# --- How a cell reads ---------------------------------------------------------------------
@pytest.mark.parametrize(
    ("written", "shown"),
    [
        ("33 minutes", "33 min"),
        ("1 hour", "1 h"),
        ("1 hour 35 minutes", "1 h 35 min"),
        ("4 hours 41 minutes", "4 h 41 min"),
        ("2-3 hours", "2-3 h"),
        ("N/A", "N/A"),
        ("una semaña", "una semaña"),  # not the source's wording: shown as it came
        (None, "N/A"),
    ],
)
def test_the_duration_reads_in_spanish_with_its_units_apart(written, shown):
    assert courses_tab._duration_es(written) == shown


@pytest.mark.parametrize(("rating", "stars"), [(5.0, "★★★★★"), (4, "★★★★☆"), (3.0, "★★★☆☆"), (1, "★☆☆☆☆"), (None, "N/A"), ("N/A", "N/A"), (4.6, "★★★★☆")])
def test_the_rating_reads_as_the_stars_the_source_fills(rating, stars):
    assert courses_tab._stars(rating) == stars


# --- The subtab ---------------------------------------------------------------------------
def test_the_subtab_sits_right_after_udemy_under_its_own_name(monkeypatch, tmp_path):
    _stub(monkeypatch, _load(monkeypatch, tmp_path, COURSES))
    layout = courses_tab.render_courses_tab()
    (bar,) = [node for node in _walk(layout) if isinstance(node, dbc.Tabs)]
    labels = [tab.label for tab in bar.children]

    assert labels == ["🔎 Todos", "Coursera", "Udemy", "LinkedIn Learning", "MS Certificaciones", "MS Applied Skills", "AWS Skill Builder", "GCP Skills Boost"]
    assert [tab.tab_id for tab in bar.children][3] == TAB_ID
    assert courses_tab.COURSES_SUBTABS[3] == (TAB_ID, PREFIX)  # the dispatcher writes its activation store like the others


def test_the_subtab_speaks_spanish_and_searches_over_title_description_and_subject(monkeypatch, tmp_path):
    _stub(monkeypatch, _load(monkeypatch, tmp_path, COURSES))
    tab = _tab(courses_tab.render_courses_tab(), TAB_ID)
    ids = {node.id for node in _walk(tab) if getattr(node, "id", None)}

    (search,) = [node for node in _walk(tab) if getattr(node, "id", None) == f"{PREFIX}-search-input"]
    (free,) = [node for node in _walk(tab) if getattr(node, "id", None) == f"{PREFIX}-free-only"]
    assert search.placeholder == "Buscar en LinkedIn Learning…"
    assert search.debounce == courses_tab.SEARCH_DEBOUNCE_MS
    assert free.label == "Solo gratis" and free.value is False
    assert {f"{PREFIX}-table-container", f"{PREFIX}-page", f"{PREFIX}-activate", f"{PREFIX}-prev", f"{PREFIX}-next", f"{PREFIX}-page-info"} <= ids
    assert _texts(next(node for node in _walk(tab) if getattr(node, "id", None) == f"{PREFIX}-table-container")) == []  # empty until its controller fills it: the spinner of the zone says the rest (T-521)
    assert not [node for node in _walk(tab) if isinstance(node, dbc.Table)]  # a shell: the table is painted when the subtab is opened


def test_the_table_shows_title_subject_duration_rating_and_whether_it_is_free(monkeypatch, tmp_path):
    frame = _load(monkeypatch, tmp_path, COURSES)
    table = courses_tab._linkedin_table(frame)
    head, body = table.children
    header = [cell.children for cell in head.children.children]
    rows = [[cell for cell in row.children] for row in body.children]

    assert header == ["Título", "Tema", "Duración", "Valoración", "Gratis"]
    first = rows[0]  # newest seen first
    link = first[0].children
    assert link.children == "Python for Data Analysis" and link.href == COURSES[1]["url"] and link.target == "_blank"
    assert [cell.children for cell in first[1:]] == ["Python", "33 min", "★★★☆☆", "✅"]
    assert [cell.children for cell in rows[1][1:]] == ["Microsoft Excel", "1 h 35 min", "★★★★★", "—"]


def test_the_page_filters_by_search_and_by_free_only(monkeypatch, tmp_path):
    _stub(monkeypatch, _load(monkeypatch, tmp_path, COURSES))

    def titles(search, free_only=False):
        content = courses_tab._linkedin_page(search, free_only, 1)["content"]
        return [] if isinstance(content, dbc.Alert) else [row.children[0].children.children for row in content.children[1].children]

    assert titles(None) == ["Python for Data Analysis", "Advanced Facebook Advertising", "Excel: Advanced Formulas and Functions"]
    assert titles("FORMULAS") == ["Excel: Advanced Formulas and Functions"]  # title
    assert titles("pandas") == ["Python for Data Analysis"]  # description
    assert titles("excel") == ["Advanced Facebook Advertising", "Excel: Advanced Formulas and Functions"]  # subject, newest seen first
    assert titles("c++") == []  # the term is looked up as it is typed, not as a pattern
    assert titles(None, True) == ["Python for Data Analysis"]
    assert titles("excel", True) == []
    assert courses_tab._linkedin_page("zzqqxxvv", False, 1)["total"] == 0
    assert courses_tab._page_info(courses_tab._linkedin_page("zzqqxxvv", False, 1)) == "Sin cursos."


def test_nothing_matching_says_so_in_spanish(monkeypatch, tmp_path):
    _stub(monkeypatch, _load(monkeypatch, tmp_path, COURSES))

    alert = courses_tab._linkedin_page("zzqqxxvv", False, 1)["content"]

    assert isinstance(alert, dbc.Alert) and alert.children == "Sin resultados."


def test_the_page_cuts_the_catalog_at_the_cloud_page_size(monkeypatch, tmp_path):
    many = [_record(f"Course {n:03d}", f"https://www.classcentral.com/course/linkedin-learning-{n:03d}") for n in range(courses_tab.CLOUD_PAGE_SIZE + 10)]
    _stub(monkeypatch, _load(monkeypatch, tmp_path, list(reversed(many))))  # the file oldest first

    first = courses_tab._linkedin_page(None, False, 1)
    second = courses_tab._linkedin_page(None, False, 2)
    assert first["showing"] == courses_tab.CLOUD_PAGE_SIZE and first["total"] == courses_tab.CLOUD_PAGE_SIZE + 10 and first["total_pages"] == 2
    assert second["showing"] == 10 and second["first"] == courses_tab.CLOUD_PAGE_SIZE + 1
    assert courses_tab._page_info(second) == f"{courses_tab.CLOUD_PAGE_SIZE + 1}–{courses_tab.CLOUD_PAGE_SIZE + 10} de {courses_tab.CLOUD_PAGE_SIZE + 10} · Página 2 de 2"
    assert courses_tab._linkedin_page(None, False, 99)["page"] == 2  # beyond the last page: the last one


def test_the_courses_join_the_unified_catalog_under_their_provider(monkeypatch, tmp_path):
    _stub(monkeypatch, _load(monkeypatch, tmp_path, COURSES))

    page = courses_tab._unified_view(None, True, 1)  # free only: one LinkedIn Learning course is free

    badges = [node.children for node in _walk(page["content"]) if isinstance(node, dbc.Badge)]
    assert badges == ["LinkedIn Learning"]


def test_the_loader_keeps_the_stamp_the_unified_catalog_dates(monkeypatch, tmp_path, caplog):
    """T-444: the frame the loader stored dropped ``scraped_at``, so «Fecha» stayed empty for LinkedIn Learning in the unified catalog.

    A stamp is read with ``read_stamp()`` and painted in the clock of Madrid: a course seen at half past eleven at night UTC on the 1st of
    December is dated the 2nd, and one whose stamp names no moment is dated "N/A", with one line of debug that does not quote it.
    """
    night = _record("Seen at night", "https://example.invalid/night", scraped_at="2026-12-01 23:30:00")  # an address made up for tests
    unreadable = _record("Unreadable", "https://example.invalid/unreadable", scraped_at="yesterday")  # an address made up for tests
    _load(monkeypatch, tmp_path, COURSES + [night, unreadable])

    with caplog.at_level(logging.DEBUG, logger=courses_tab.logger.name):
        dates = {course["title"]: course["date"] for course in courses_tab.unified_catalog()}

    assert dates == {
        "Advanced Facebook Advertising": "2026-12-01",
        "Python for Data Analysis": "2026-12-01",
        "Excel: Advanced Formulas and Functions": "2026-12-01",
        "Seen at night": "2026-12-02",
        "Unreadable": "N/A",
    }
    debug = [record.getMessage() for record in caplog.records if record.name == courses_tab.logger.name and record.levelno == logging.DEBUG]
    assert debug == ["Debug (Courses): a stamp read by the unified catalog names no moment (ValueError): its cell shows N/A."]


def test_the_controller_reads_the_search_box_and_the_free_only_box():
    app = Dash(__name__)
    courses_tab.register_courses_callbacks(app)
    (key,) = [key for key in app.callback_map if f"{PREFIX}-table-container" in key]
    callback = app.callback_map[key]

    assert {spec["id"] for spec in callback["inputs"]} == {f"{PREFIX}-search-input", f"{PREFIX}-free-only", f"{PREFIX}-prev", f"{PREFIX}-next", f"{PREFIX}-activate"}
    assert [spec["id"] for spec in callback["state"]] == [f"{PREFIX}-page"]
    assert f"{PREFIX}-page-info" in key and f"{PREFIX}-page" in key


def test_a_subtab_without_courses_says_so_and_keeps_its_shell_hidden(monkeypatch):
    # The catalog is read with the first render of the tab, not at import (T-322): the load is marked as done by hand.
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", {"linkedin_learning": True})

    tab = courses_tab.render_linkedin_learning_sub_tab(pd.DataFrame())

    message, hidden = tab.children
    assert message.children == "Sin cursos de LinkedIn Learning todavía." and message.color == "info"
    assert hidden.hidden is True
    assert {f"{PREFIX}-table-container", f"{PREFIX}-search-input", f"{PREFIX}-page", f"{PREFIX}-activate"} <= {node.id for node in _walk(hidden) if getattr(node, "id", None)}


def test_a_catalog_that_failed_to_load_says_so(monkeypatch):
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", {"linkedin_learning": False})

    tab = courses_tab.render_linkedin_learning_sub_tab(pd.DataFrame())

    message, hidden = tab.children
    assert message.color == "danger" and "LinkedIn Learning" in message.children
    assert hidden.hidden is True


def test_every_id_the_controller_uses_is_in_the_subtab(monkeypatch, tmp_path):
    """The renderer refuses to fire a callback while one of its ids is not in the page."""
    _stub(monkeypatch, _load(monkeypatch, tmp_path, COURSES))
    app = Dash(__name__)
    app.layout = courses_tab.render_courses_tab()
    courses_tab.register_courses_callbacks(app)
    ids = {node.id for node in _walk(app.layout) if isinstance(getattr(node, "id", None), str)}

    used = {spec["id"] for cb in app._callback_list for spec in cb["inputs"] + cb["state"] if PREFIX in spec["id"]}
    assert used and used <= ids


def test_the_data_path_is_the_file_the_etl_writes():
    assert courses_tab.LINKEDIN_LEARNING_DATA_PATH.replace("\\", "/").endswith("data/linkedin_learning/linkedin_learning_courses.json")
    assert "linkedin_learning" in courses_tab.ALL_COURSES_DATA and "linkedin_learning" in courses_tab.COURSES_DATA_LOADED
