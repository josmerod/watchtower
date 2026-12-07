"""Tests for the Learning tab's subtab list (T-128, T-144).

Pins which providers the tab offers, so a source that was removed on purpose
(freeCodeCamp, HF Learn, DeepLearning.AI — the user judged them low quality)
does not creep back with a copied config block, and that the Microsoft Learn
catalog is offered as two subtabs, certifications and applied skills, each with
its own search box and table callback. LinkedIn Learning, read through Class
Central, joined the bar after Udemy (T-124). The tab's chrome — headers,
placeholders, labels, pagers and empty states — is Spanish (T-248); what a
source says (titles, levels, the catalog's own lines) is data and stays. A date of the tab is read in the clock of Madrid and the
unified catalog dates a course of every provider (T-444). Fixtures only: the in-memory data is stubbed and the loader is kept away from data/.
"""

import json
import logging
import time

import dash_bootstrap_components as dbc
import pandas as pd
import pytest
from dash import Dash, html

from src.repositories.repository_manager import create_courses_repository_manager
from src.etl.goldigging import goldigging_coursera_courses as etl
from src.web.dashboard import utils as dashboard_utils
from src.web.dashboard.components import courses_tab

EXPECTED_SUBTABS = ["🔎 Todos", "Coursera", "Udemy", "LinkedIn Learning", "MS Certificaciones", "MS Applied Skills", "AWS Skill Builder", "GCP Skills Boost"]
# The search box of each Microsoft subtab: the id of its controls and its placeholder
CERTS_SEARCH = courses_tab.MS_CREDENTIAL_KINDS["certs"]["search_id"]
APPLIED_SEARCH = courses_tab.MS_CREDENTIAL_KINDS["applied"]["search_id"]

# Shaped like ms_applied_skills.json after load_ms_applied_skills_data():
# the ETL copies the credential type into `category`.
MS_CREDENTIALS = [
    {"title": "Microsoft Certified: Azure Administrator Associate", "category": "cert", "subject": "N/A", "level": "Intermediate", "roles": ["administrator"], "url": "https://learn.microsoft.com/a", "detected_str": "2026-07-22"},
    {"title": "GitHub Administration", "category": "cert", "subject": "N/A", "level": "Intermediate", "roles": ["devops-engineer"], "url": "https://learn.microsoft.com/b", "detected_str": "2026-07-22"},
    {"title": "Microsoft Applied Skills: Develop AI agents on Azure", "category": "applied_skill", "subject": "Artificial Intelligence", "level": "Intermediate", "roles": ["ai-engineer"], "url": "https://learn.microsoft.com/c", "detected_str": "2026-10-14"},
    {"title": "Unlabelled credential", "category": "N/A", "subject": "N/A", "level": "Beginner", "roles": "N/A", "url": "https://learn.microsoft.com/d", "detected_str": "2026-10-14"},
]


def _walk(component):
    """Yield every Dash component in a layout tree (children may be str/None/component/list)."""
    yield component
    children = getattr(component, "children", None)
    if children is None:
        return
    if not isinstance(children, (list, tuple)):
        children = [children]
    for child in children:
        if hasattr(child, "children") or hasattr(child, "id"):
            yield from _walk(child)


def _stubbed_layout(monkeypatch, frames=None):
    """Render the Learning tab on stubbed in-memory data (empty catalogs unless `frames` says otherwise)."""
    frames = frames or {key: pd.DataFrame() for key in courses_tab.ALL_COURSES_DATA}
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", frames)
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", dict.fromkeys(frames, True))
    monkeypatch.setattr(courses_tab, "_COURSES_LOADED_AT", time.time())  # fresh enough: ensure_courses_data() must not reload
    monkeypatch.setattr(courses_tab, "load_all_courses_data", lambda: None)
    return courses_tab.render_courses_tab()


def _subtab_labels(monkeypatch):
    """Return the subtab labels of the Learning tab rendered on empty catalogs."""
    layout = _stubbed_layout(monkeypatch)
    tabs = [component for component in _walk(layout) if isinstance(component, dbc.Tabs)]
    assert len(tabs) == 1 and tabs[0].id == "courses-main-tabs"
    return [tab.label for tab in tabs[0].children]


def _ms_frames():
    return {key: pd.DataFrame() for key in courses_tab.ALL_COURSES_DATA} | {"ms_skills": pd.DataFrame(MS_CREDENTIALS)}


def _table_texts(table):
    """Return (header cell texts, row cell texts) of a simple dbc.Table."""
    head, body = table.children
    header = [cell.children for cell in head.children.children]
    rows = [[cell.children for cell in row.children] for row in body.children]
    return header, rows


def test_learning_tab_offers_only_the_kept_providers(monkeypatch):
    assert _subtab_labels(monkeypatch) == EXPECTED_SUBTABS


def test_ms_certifications_and_applied_skills_get_one_subtab_each(monkeypatch):
    layout = _stubbed_layout(monkeypatch, _ms_frames())
    tabs = [component for component in _walk(layout) if isinstance(component, dbc.Tabs)]
    tab_ids = {tab.tab_id for tab in tabs[0].children}
    ids = {component.id for component in _walk(layout) if getattr(component, "id", None)}

    assert {"tab-ms-certs", "tab-ms-applied"} <= tab_ids
    assert "tab-ms-skills" not in tab_ids  # the merged "MS Credentials" subtab is gone
    for kind in ("certs", "applied"):
        assert courses_tab.MS_CREDENTIAL_KINDS[kind]["search_id"] in ids
        assert courses_tab.MS_CREDENTIAL_KINDS[kind]["table_id"] in ids


def test_split_ms_credentials_partitions_the_catalog():
    certs, applied = courses_tab.split_ms_credentials(pd.DataFrame(MS_CREDENTIALS))

    assert certs["title"].tolist() == ["Microsoft Certified: Azure Administrator Associate", "GitHub Administration"]
    # An unlabelled credential is not dropped: it stays with the applied skills, the ETL's own fallback.
    assert applied["title"].tolist() == ["Microsoft Applied Skills: Develop AI agents on Azure", "Unlabelled credential"]
    assert len(certs) + len(applied) == len(MS_CREDENTIALS)

    empty_certs, empty_applied = courses_tab.split_ms_credentials(pd.DataFrame())
    assert empty_certs.empty and empty_applied.empty


def test_ms_table_shows_the_subject_only_where_it_exists(monkeypatch):
    certs, applied = courses_tab.split_ms_credentials(pd.DataFrame(MS_CREDENTIALS))

    cert_header, cert_rows = _table_texts(courses_tab._ms_credentials_table(certs, "certs"))
    assert cert_header == ["Título", "Nivel", "Roles", "Primera detección"]  # certifications carry no subject: no all-"N/A" column
    assert cert_rows[0][1:3] == ["Intermediate", "Administrador"]  # the level is the catalog's value; the role label is the tab's
    assert cert_rows[0][0].children == "Azure Administrator Associate"  # the kind prefix only repeats the subtab label
    assert cert_rows[0][0].href == "https://learn.microsoft.com/a"
    assert cert_rows[1][0].children == "GitHub Administration"  # a title without the prefix is left alone

    applied_header, applied_rows = _table_texts(courses_tab._ms_credentials_table(applied, "applied"))
    assert applied_header == ["Título", "Tema", "Nivel", "Roles", "Primera detección"]
    assert applied_rows[0][1:3] == ["Artificial Intelligence", "Intermediate"]
    assert applied_rows[0][3] == "Ingeniero de IA"
    assert applied_rows[1][3] == "N/A"  # no roles


def test_ms_role_labels_are_spanish_and_no_two_roles_collapse():
    """Every role id seen in the production catalog on 2026-11-26, plus network-engineer, seen on 2026-12-01 (T-248)."""
    vocabulary = [
        "administrator",
        "developer",
        "solution-architect",
        "ai-engineer",
        "functional-consultant",
        "business-user",
        "devops-engineer",
        "maker",
        "business-analyst",
        "data-engineer",
        "database-administrator",
        "security-engineer",
        "data-analyst",
        "security-operations-analyst",
        "student",
        "ip-admin",
        "support-engineer",
        "technology-manager",
        "business-leader",
        "ai-edge-engineer",
        "business-owner",
        "identity-access-admin",
        "platform-engineer",
        "service-adoption-specialist",
        "network-engineer",
    ]

    labels = [courses_tab._ms_role_label(role) for role in vocabulary]

    assert "Ingeniero de IA" in labels and "Ingeniero de DevOps" in labels and "Administrador de IP" in labels
    assert labels == [courses_tab._MS_ROLE_LABELS[role] for role in vocabulary]  # every role of the catalog has a name of its own
    assert not [label for label in labels if "-" in label or label != label.strip()]
    assert len(set(labels)) == len(vocabulary)  # no two roles collapse into the same label


def test_an_ms_role_the_catalog_adds_later_keeps_its_id_as_label():
    """A role outside the map is shown, not dropped: its id, capitalized word by word, the way every role used to read."""
    assert courses_tab._ms_role_label("quantum-solutions-architect") == "Quantum Solutions Architect"
    assert courses_tab._ms_role_label("new-ai-role") == "New AI Role"


def test_ms_search_matches_the_full_title_subject_and_roles(monkeypatch):
    _, applied = courses_tab.split_ms_credentials(pd.DataFrame(MS_CREDENTIALS))

    def titles(search_term):
        return courses_tab._search_ms_credentials(applied, search_term)["title"].tolist()

    assert titles("microsoft applied") == ["Microsoft Applied Skills: Develop AI agents on Azure"]  # the prefix is gone from the link text, not from the search
    assert titles("intelligence") == ["Microsoft Applied Skills: Develop AI agents on Azure"]
    assert titles("AI-ENGINEER") == ["Microsoft Applied Skills: Develop AI agents on Azure"]  # the catalog's own id still finds it
    assert titles("ingeniero") == ["Microsoft Applied Skills: Develop AI agents on Azure"]  # and so does the Spanish label the table shows
    assert titles("nothing-matches") == []
    assert len(titles(None)) == 2


# Every "Microsoft 365 Certified: " title of the public catalog (learn.microsoft.com/api/catalog) on 2026-11-28.
# The board counted nine in production: the prefix is dropped wherever it is.
M365_CERTIFIED = [
    "Microsoft 365 Certified: Messaging Administrator Associate",
    "Microsoft 365 Certified: Teams Voice Engineer Expert",
    "Microsoft 365 Certified: Security Administrator Associate",
    "Microsoft 365 Certified: Teams Application Developer Associate",
    "Microsoft 365 Certified: Teams Support Engineer Specialty",
    "Microsoft 365 Certified: Teams Administrator Associate",
    "Microsoft 365 Certified: Fundamentals",
    "Microsoft 365 Certified: Endpoint Administrator Associate",
    "Microsoft 365 Certified: Exchange Online Support Engineer Specialty",
    "Microsoft 365 Certified: Microsoft 365 and AI Services Administrator Associate",
    "Microsoft 365 Certified: Administrator Expert",
    "Microsoft 365 Certified: Collaboration Communications Systems Engineer Associate",
    "Microsoft 365 Certified: Copilot and Agent Administration Fundamentals",
    "Microsoft 365 Certified: Teamwork Administrator Associate",
]


def _certification_rows(*titles):
    return pd.DataFrame([{"title": title, "category": "cert", "level": "N/A", "roles": "N/A", "url": f"https://learn.microsoft.com/{index}", "detected_str": "2026-11-28"} for index, title in enumerate(titles)])


def test_ms_table_drops_the_microsoft_365_certified_prefix():
    """The prefix only repeats the subtab label (T-210): nine certifications kept it in front of their title."""
    _, rows = _table_texts(courses_tab._ms_credentials_table(_certification_rows(*M365_CERTIFIED), "certs"))

    assert [row[0].children for row in rows] == [title.removeprefix("Microsoft 365 Certified: ") for title in M365_CERTIFIED]
    assert [row[0].href for row in rows] == [f"https://learn.microsoft.com/{index}" for index in range(len(M365_CERTIFIED))]  # the link is the catalog's


@pytest.mark.parametrize(
    "title,shown",
    [
        ("Microsoft Certified: Azure Administrator Associate", "Azure Administrator Associate"),
        ("Microsoft Applied Skills: Develop AI agents on Azure", "Develop AI agents on Azure"),
        ("Microsoft 365 Certified: Administrator Expert", "Administrator Expert"),
        ("Microsoft Azure Certified: Fabric Analytics Engineer Associate", "Fabric Analytics Engineer Associate"),  # the next family of the same shape
        ("Microsoft Certified: Dynamics 365: Finance and Operations Apps Developer Associate", "Dynamics 365: Finance and Operations Apps Developer Associate"),  # only what is in front goes
    ],
)
def test_ms_table_drops_the_kind_prefix(title, shown):
    _, rows = _table_texts(courses_tab._ms_credentials_table(_certification_rows(title), "certs"))

    assert rows[0][0].children == shown


@pytest.mark.parametrize(
    "title",
    [
        "MTA: Introduction to Programming Using Python",
        "MCSA: Web Applications",
        "MCSE: Core Infrastructure",
        "MCSD: App Builder",
        "GitHub Certified: Agentic AI Developer",
        "Microsoft Office Specialist: Expert (Office 2019)",  # without its family the title says nothing about Office
        "Microsoft Office Specialist 2013 Master",  # no kind in front
        "Microsoft Certified Educator",
        "Unlabelled credential",
    ],
)
def test_ms_table_keeps_what_the_other_families_have_in_front_of_their_titles(title):
    _, rows = _table_texts(courses_tab._ms_credentials_table(_certification_rows(title), "certs"))

    assert rows[0][0].children == title


def test_unified_catalog_badges_each_ms_credential_by_its_kind(monkeypatch):
    """The unified table is painted by its controller (T-177), so the badges are read from a built page."""
    _stubbed_layout(monkeypatch, _ms_frames())
    page = courses_tab._unified_view(None, False, 1)
    badges = [component.children for component in _walk(page["content"]) if isinstance(component, dbc.Badge)]

    assert badges.count("MS Certificación") == 2
    assert badges.count("MS Applied Skill") == 2
    assert "Microsoft" not in badges


def test_the_retirada_column_tells_a_current_row_from_a_retired_one():
    """One row of each kind the catalog holds (T-212): "Sí" on every row read as if all were retired."""
    # Shaped like ms_applied_skills.json after load_ms_applied_skills_data(): the loader fills a missing date with "N/A".
    retired_on = {"category": "cert", "subject": "N/A", "level": "Intermediate", "roles": "N/A", "url": "https://learn.microsoft.com/", "detected_str": "2026-11-28"}
    certs = pd.DataFrame(
        [
            retired_on | {"title": "Current certification", "retired": False, "retirement_date": "N/A"},
            retired_on | {"title": "Retired with a date", "retired": True, "retirement_date": "2026-06-30"},
            retired_on | {"title": "Retired without a date", "retired": True, "retirement_date": None},
            retired_on | {"title": "Current until it is retired", "retired": False, "retirement_date": "2027-02-01"},
        ]
    )

    header, rows = _table_texts(courses_tab._ms_credentials_table(certs, "certs", with_retired=True))

    assert header[-1] == "Retirada"
    retirada = {row[0].children: row[-1] for row in rows}  # by title: the order is the one the controller hands over
    assert retirada == {
        "Current certification": "—",
        "Retired with a date": "2026-06-30",
        "Retired without a date": "Sí, sin fecha",
        "Current until it is retired": "2027-02-01",
    }


def test_each_ms_subtab_owns_exactly_one_table_callback():
    app = Dash(__name__)
    courses_tab.register_courses_callbacks(app)
    owners = {}
    for key in app.callback_map:
        output_id = key.split(".")[0]
        owners[output_id] = owners.get(output_id, 0) + 1

    for kind in ("certs", "applied"):
        assert owners[courses_tab.MS_CREDENTIAL_KINDS[kind]["table_id"]] == 1
        assert owners.get(courses_tab.MS_CREDENTIAL_KINDS[kind]["search_id"], 0) == 0  # the search box is only ever an Input
    assert "ms-skills-table-container" not in owners


def test_ms_subtab_without_rows_says_so_instead_of_rendering_an_empty_table(monkeypatch):
    html_div = courses_tab.render_ms_credentials_sub_tab("certs", pd.DataFrame())
    alert = next(component for component in _walk(html_div) if isinstance(component, dbc.Alert))
    assert "MS Certificaciones" in alert.children


# --- Language filter of the AWS Skill Builder and GCP Skills Boost subtabs (T-146, T-147) ---------

# Shaped like aws_skill_builder.json / gcp_skills_boost.json after their loaders: `language` as the ETLs write it.
AWS_COURSES = pd.DataFrame(
    [
        {"title": "Introducción a AWS", "url": "https://www.classcentral.com/course/1", "language": "es", "description": "Beginner · 1 hour · Free", "detected_str": "2026-11-27"},
        {"title": "Introduction to Blockchain", "url": "https://www.classcentral.com/course/2", "language": "en", "description": "Beginner · 1 hour · 4.8/5 (8 ratings) · Free", "detected_str": "2026-11-27"},
    ]
)
GCP_COURSES = pd.DataFrame(
    [
        {"title": "Create a VPC using Cloud Shell", "url": "https://partner.skills.google/focuses/134707", "language": "en", "course_type": "lab", "description": "Create a VPC", "duration": "1 hour", "level": "introductory", "detected_str": "2026-11-27"},
        {"title": "Explora y crea informes con Data Studio", "url": "https://partner.skills.google/focuses/99", "language": "en+es", "course_type": "course", "description": "Reports", "duration": "1 hour", "level": "introductory", "detected_str": "2026-11-27"},
    ]
)


def _cloud_frames():
    return {key: pd.DataFrame() for key in courses_tab.ALL_COURSES_DATA} | {"aws_skills": AWS_COURSES, "gcp_skills": GCP_COURSES}


def _dropdown(layout, dropdown_id):
    (dropdown,) = [component for component in _walk(layout) if getattr(component, "id", None) == dropdown_id]
    return dropdown


def test_aws_and_gcp_subtabs_offer_a_language_filter(monkeypatch):
    layout = _stubbed_layout(monkeypatch, _cloud_frames())

    aws = _dropdown(layout, "aws-skills-language-dropdown")
    gcp = _dropdown(layout, "gcp-skills-language-dropdown")

    assert [(option["label"], option["value"]) for option in aws.options] == [("Español", "es"), ("Inglés", "en")]
    assert [(option["label"], option["value"]) for option in gcp.options] == [("Inglés", "en"), ("Inglés + español", "en+es")]
    assert aws.placeholder == gcp.placeholder == "Idioma…"


def test_a_catalog_written_before_the_language_existed_offers_no_filter():
    legacy = pd.DataFrame([{"title": "AWS SimuLearn: 엣지에서의 ETL", "url": "https://www.classcentral.com/course/0", "language": "N/A"}])

    assert courses_tab.language_options(legacy) == []
    assert courses_tab.language_options(pd.DataFrame([{"title": "No language column"}])) == []
    assert len(courses_tab.filter_by_language(legacy, "es")) == 0
    assert len(courses_tab.filter_by_language(legacy, None)) == 1  # no language chosen: nothing is filtered


def test_language_filter_keeps_only_the_courses_in_that_language():
    spanish = courses_tab.filter_by_language(AWS_COURSES, "es")

    assert spanish["title"].tolist() == ["Introducción a AWS"]
    assert len(courses_tab.filter_by_language(AWS_COURSES, None)) == 2
    assert courses_tab.filter_by_language(GCP_COURSES, "en+es")["title"].tolist() == ["Explora y crea informes con Data Studio"]


def test_cloud_tables_render_the_rows_they_are_given():
    header, rows = _table_texts(courses_tab._aws_skills_table(courses_tab.filter_by_language(AWS_COURSES, "en")))

    assert header == ["Título", "Información", "Primera detección"]
    assert rows[0][0].children == "Introduction to Blockchain" and rows[0][0].href == "https://www.classcentral.com/course/2"
    assert rows[0][1] == "Beginner · 1 hour · 4.8/5 (8 ratings) · Free"  # the catalog's own line: data, not the tab's chrome
    header, rows = _table_texts(courses_tab._gcp_skills_table(courses_tab.filter_by_language(GCP_COURSES, "en")))
    assert header == ["Título", "Tipo", "Descripción", "Duración", "Nivel", "Primera detección"]
    assert [row[1] for row in rows] == ["lab"]


# --- The tab's chrome is Spanish (T-248) -------------------------------------------------------------------------


def _placeholders(layout):
    return {component.id: component.placeholder for component in _walk(layout) if getattr(component, "placeholder", None)}


def _texts(component):
    """Every string a layout tree carries, in document order."""
    if isinstance(component, str):
        return [component]
    children = getattr(component, "children", None)
    if children is None:
        return []
    if not isinstance(children, (list, tuple)):
        children = [children]
    return [text for child in children for text in _texts(child)]


def test_coursera_and_udemy_tables_have_spanish_headers_and_placeholders(monkeypatch):
    """The two oldest subtabs read in English while the rest of the tab was translated (T-248)."""
    coursera = pd.DataFrame([{"title": "A course", "url": "https://www.coursera.org/a", "institution": "Inst", "subject": "Data Science", "language": "English", "duration": "N/A", "is_free": False, "scraped_at": pd.Timestamp("2026-11-01T23:30:00+00:00")}])
    udemy = pd.DataFrame([{"title": "A course", "url": "https://www.udemy.com/a", "language": "English", "category": "Development", "subcategory": "Web Development", "scraped_at": pd.Timestamp("2026-11-01")}])
    layout = _stubbed_layout(monkeypatch, {key: pd.DataFrame() for key in courses_tab.ALL_COURSES_DATA} | {"coursera": coursera, "udemy": udemy})

    header, rows = _table_texts(courses_tab.create_coursera_table(coursera))
    assert header == ["Título", "Institución", "Tema", "Idioma", "Duración", "Fecha de alta"]  # the day of the stamp, as Udemy: the table sorts by it
    assert rows[0][-1] == "2026-11-02"  # the day of the instant in the clock of Madrid (half past midnight on the 2nd in Spain)
    header, rows = _table_texts(courses_tab.create_udemy_table(udemy))
    assert header == ["Título", "Idioma", "Categoría", "Subcategoría", "Fecha de alta"]
    assert rows[0][-1] == "2026-11-01"  # dates stay ISO, like the Primera detección column
    assert _texts(courses_tab.create_coursera_table(coursera.iloc[0:0])) == ["Sin resultados."]
    assert _texts(courses_tab.create_udemy_table(udemy.iloc[0:0])) == ["Sin resultados."]

    assert _placeholders(layout) == {
        "courses-global-search": "🔎 Buscar en 2 cursos de todos los proveedores…",
        "coursera-search-input": "Buscar por título o descripción…",
        "coursera-subject-dropdown": "Tema…",
        "coursera-language-dropdown": "Idioma…",
        "udemy-search-input": "Buscar por título…",
        "udemy-language-dropdown": "Idioma…",
        "udemy-category-dropdown": "Categoría…",
        CERTS_SEARCH: "Buscar por título o rol…",
        APPLIED_SEARCH: "Buscar por título, tema o rol…",
        "aws-skills-search-input": "Buscar por título…",
        "aws-skills-language-dropdown": "Idioma…",
        "gcp-skills-search-input": "Buscar por título o descripción…",
        "gcp-skills-language-dropdown": "Idioma…",
        "linkedin-learning-search-input": "Buscar en LinkedIn Learning…",
    }
    assert {component.id: component.label for component in _walk(layout) if isinstance(component, dbc.Checkbox) and component.id == "coursera-free-checkbox"} == {"coursera-free-checkbox": "Solo gratis"}

    texts = _texts(layout)
    assert texts.count("« Anterior") == 6 and texts.count("Siguiente »") == 6  # the two numbered pagers and the four shared bars read alike
    assert texts.count("de") == 2  # the "page X de Y" of the two numbered pagers
    assert not [text for text in texts if text in ("Previous", "Next »", "of", "Only Free Courses", "Filter by language", "Filter by subject")]


def test_a_subtab_without_a_table_says_why_in_spanish(monkeypatch):
    frames = {key: pd.DataFrame() for key in courses_tab.ALL_COURSES_DATA}
    loaded = dict.fromkeys(frames, True)
    loaded["coursera"] = False
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", frames)
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", loaded)
    monkeypatch.setattr(courses_tab, "_COURSES_LOADED_AT", time.time())
    monkeypatch.setattr(courses_tab, "load_all_courses_data", lambda: None)

    messages = [alert.children for alert in _walk(courses_tab.render_courses_tab()) if isinstance(alert, dbc.Alert)]

    assert "No se pudieron cargar los cursos de Coursera. Revisa los logs." in messages
    assert "Sin cursos de Udemy todavía (el archivo puede estar vacío)." in messages
    assert "Sin cursos de LinkedIn Learning todavía." in messages
    assert "Sin datos de MS Certificaciones todavía." in messages
    assert "Sin datos de AWS Skill Builder todavía." in messages
    assert "Sin datos de GCP Skills Boost todavía." in messages
    assert not [message for message in messages if "failed to load" in message or "currently available" in message]


def test_a_tab_where_nothing_loaded_says_so_in_spanish(monkeypatch):
    frames = {key: pd.DataFrame() for key in courses_tab.ALL_COURSES_DATA}
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", frames)
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", dict.fromkeys(frames, False))
    monkeypatch.setattr(courses_tab, "_COURSES_LOADED_AT", time.time())
    monkeypatch.setattr(courses_tab, "load_all_courses_data", lambda: None)

    assert _texts(courses_tab.render_courses_tab()) == ["No se pudo cargar ningún catálogo de cursos. Revisa las fuentes de datos y los ETL."]


def test_the_numbered_pagers_wrap_on_a_phone_like_the_shared_bar():
    """At 390 px the Coursera and Udemy pagers ran past the right edge of their pane and cut «Siguiente »» off (T-248, like T-252)."""
    for prefix in ("coursera", "udemy"):
        wrapper = courses_tab._numbered_pager(prefix)
        controls = wrapper.children[1]
        assert wrapper.style["flexWrap"] == "wrap" and wrapper.style["rowGap"], prefix  # the line of the pager goes under when it does not fit
        assert controls.style["flexWrap"] == "wrap" and controls.style["whiteSpace"] == "nowrap", prefix  # the buttons break into lines, not their words


def test_udemy_fillers_and_language_labels_are_spanish(monkeypatch, tmp_path):
    """The Udemy loader writes the fillers the dropdowns and the cells show: they are the tab's words, not the ETL's."""
    assert courses_tab.LANGUAGE_LABELS == {"es": "Español", "en": "Inglés", "en+es": "Inglés + español"}

    path = tmp_path / "udemy_courses.json"
    path.write_text(
        json.dumps(
            [
                {"title": "A", "url": "https://udemy.com/a", "scraped_at": "2026-11-01T00:00:00Z"},
                {"title": "B", "url": "https://udemy.com/b", "language": "English", "category": "Development", "subcategory": "Web Development", "scraped_at": "2026-11-02T00:00:00Z"},
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(courses_tab, "UDEMY_DATA_PATH", path)
    frames = {key: pd.DataFrame() for key in courses_tab.ALL_COURSES_DATA}
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", frames)
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", dict.fromkeys(frames, False))

    courses_tab.load_udemy_data()

    assert courses_tab.COURSES_DATA_LOADED["udemy"] is True
    shown = courses_tab.ALL_COURSES_DATA["udemy"].set_index("title")[["language", "category", "subcategory"]]
    assert shown.loc["A"].tolist() == ["Desconocido", "Otros", "Otros"]  # what the ETL left empty
    assert shown.loc["B"].tolist() == ["English", "Development", "Web Development"]  # what the ETL wrote: the source's words


# --- A column of stamps said three ways (T-409) ---------------------------------------------------------------
# From T-409 on a file mixes the rows a run kept from the one before, written without their zone, with those it rebuilt
# through a model, written with it; the shapes differ too, because ``isoformat()`` writes the fraction of a second only
# when it is not zero, and a source may say ``Z``. The Coursera and Udemy loaders read each stamp on its own
# (``parse_date_universal``), so the three columns give the same instants. The same five, in the order of the file: the
# 26th at 23:30 and a fraction, the 27th at 12:20, the 28th at 12:20, the 25th at nine, and a row without a stamp.
STAMP_COLUMNS = {
    "all with a zone": ["2026-11-26T23:30:00.123456+00:00", "2026-11-27T12:20:00+00:00", "2026-11-28T12:20:00Z", "2026-11-25T09:00:00+00:00", None],
    "all without": ["2026-11-26T23:30:00.123456", "2026-11-27T12:20:00", "2026-11-28T12:20:00", "2026-11-25T09:00:00", None],
    "MIXED": ["2026-11-26T23:30:00.123456", "2026-11-27T12:20:00+00:00", "2026-11-28T12:20:00Z", "2026-11-25T09:00:00", None],
}


def _catalog(tmp_path, name, field, stamps):
    path = tmp_path / name
    path.write_text(json.dumps([{"title": f"Course {index}", "url": f"https://example.invalid/{index}", field: stamp} for index, stamp in enumerate(stamps)]), encoding="utf-8")
    return path


@pytest.mark.parametrize("stamps", STAMP_COLUMNS.values(), ids=list(STAMP_COLUMNS))
def test_udemy_orders_the_courses_by_the_instant_whichever_way_their_stamps_say_it(monkeypatch, tmp_path, stamps):
    """The loader sorts by the instant, and the table shows the day of that instant in the clock of Madrid (T-444)."""
    monkeypatch.setattr(courses_tab, "UDEMY_DATA_PATH", _catalog(tmp_path, "udemy_courses.json", "scraped_at", stamps))
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", {})
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", {})

    courses_tab.load_udemy_data()

    frame = courses_tab.ALL_COURSES_DATA["udemy"]
    assert frame["title"].tolist() == ["Course 2", "Course 1", "Course 0", "Course 3", "Course 4"]  # newest first, the row without a stamp last
    _, rows = _table_texts(courses_tab.create_udemy_table(frame))
    assert [row[-1] for row in rows] == ["2026-11-28", "2026-11-27", "2026-11-27", "2026-11-25", "N/A"]  # the 26th at 23:30 UTC is already the 27th in Spain


@pytest.mark.parametrize("stamps", STAMP_COLUMNS.values(), ids=list(STAMP_COLUMNS))
def test_coursera_loads_a_catalog_whichever_way_its_stamps_say_them(monkeypatch, tmp_path, stamps):
    """The catalog the Coursera ETLs add to on every run: the stamps of the rows kept mix with those of the new ones.

    Both ETLs date every course with ``scraped_at``, and the loader reads it stamp by stamp with the same reader as Udemy
    (``parse_date_universal``): it sorts by the instant, newest first and a row without a stamp last, and the table shows the
    day of that instant in the clock of Madrid (T-444). The loader read ``retrieved_at`` and ``last_updated`` alone, names
    neither ETL writes: it wrote over the stamps of the file with an empty column and showed the file in its order.
    """
    catalog = _catalog(tmp_path, "coursera_courses.json", "scraped_at", stamps)
    monkeypatch.setattr(courses_tab, "COURSERA_DATA_PATHS", [str(catalog)])
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", {})
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", {})

    courses_tab.load_coursera_data()

    frame = courses_tab.ALL_COURSES_DATA["coursera"]
    assert frame["title"].tolist() == ["Course 2", "Course 1", "Course 0", "Course 3", "Course 4"]  # newest first, the row without a stamp last
    _, rows = _table_texts(courses_tab.create_coursera_table(frame))
    assert [row[-1] for row in rows] == ["2026-11-28", "2026-11-27", "2026-11-27", "2026-11-25", "N/A"]  # the 26th at 23:30 UTC is already the 27th in Spain
    assert courses_tab.COURSES_DATA_LOADED["coursera"] is True


@pytest.mark.parametrize("field", ["retrieved_at", "last_updated"])
def test_coursera_reads_the_added_date_under_an_older_name_too(monkeypatch, tmp_path, field):
    """A file that dates its rows as ``retrieved_at`` or ``last_updated``, names neither ETL writes today, is read as before."""
    catalog = _catalog(tmp_path, "coursera_courses.json", field, STAMP_COLUMNS["MIXED"])
    monkeypatch.setattr(courses_tab, "COURSERA_DATA_PATHS", [str(catalog)])
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", {})
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", {})

    courses_tab.load_coursera_data()

    assert courses_tab.ALL_COURSES_DATA["coursera"]["title"].tolist() == ["Course 2", "Course 1", "Course 0", "Course 3", "Course 4"]


def test_a_file_with_scraped_at_beside_an_older_name_is_read_by_scraped_at(monkeypatch, tmp_path):
    """Of two names in one file ``scraped_at`` is the one read: two in one column would hand the reader a frame, and it raised.

    Each course carries both names, and they disagree: the order says which one was read.
    """
    catalog = tmp_path / "coursera_courses.json"
    catalog.write_text(
        json.dumps(
            [
                {"title": "Course 0", "url": "https://example.invalid/0", "scraped_at": "2026-11-28T12:20:00Z", "last_updated": "2026-01-01T00:00:00"},  # a host made up for tests
                {"title": "Course 1", "url": "https://example.invalid/1", "scraped_at": "2026-11-27T12:20:00", "last_updated": "2026-12-05T00:00:00"},
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(courses_tab, "COURSERA_DATA_PATHS", [str(catalog)])
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", {})
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", {})

    courses_tab.load_coursera_data()

    assert courses_tab.ALL_COURSES_DATA["coursera"]["title"].tolist() == ["Course 0", "Course 1"]


def _writes_to(key: str, component_id: str) -> bool:
    """Whether the callback whose output the app lists as ``key`` writes to ``component_id``.

    A controller that writes several components is listed as one ``..a.x...b.y..`` key, so the id cannot be read
    in front of the first dot.
    """
    parts = key[2:-2].split("...") if key.startswith("..") else [key]
    return any(part.split(".")[0] == component_id for part in parts)


def test_cloud_table_callbacks_read_the_search_box_and_the_language_filter():
    app = Dash(__name__)
    courses_tab.register_courses_callbacks(app)

    for table_id, dropdown_id in (("aws-skills-table-container", "aws-skills-language-dropdown"), ("gcp-skills-table-container", "gcp-skills-language-dropdown")):
        owners = [key for key in app.callback_map if _writes_to(key, table_id)]
        assert len(owners) == 1, table_id
        inputs = {spec["id"] for spec in app.callback_map[owners[0]]["inputs"]}
        assert dropdown_id in inputs, table_id
    assert not [key for key in app.callback_map if _writes_to(key, "aws-skills-language-dropdown") or _writes_to(key, "gcp-skills-language-dropdown")]  # the dropdown is only ever an Input


# --- Which Coursera file is read first (T-393) ---
# Two registered ETLs scrape Class Central's Coursera provider page. goldigging_coursera_courses.py adds what each
# run reads to a catalog (data/coursera/coursera_courses.json); goldigging_deeplearningai_courses.py, a module of
# historical name, replaces its own file with the last pages of the site on every run
# (data/classcentral/coursera_courses.json). The subtab shows the catalog and reads the other file only when the
# catalog is missing.
COURSERA_CATALOG = ("coursera", "coursera_courses.json")
COURSERA_LAST_PAGES = ("classcentral", "coursera_courses.json")


def _coursera_root(tmp_path, *present):
    """A data root with one one-course file for each entry of ``present``; returns (catalog, last pages), paths under it."""
    files = []
    for parts, title in ((COURSERA_CATALOG, "Course of the catalog"), (COURSERA_LAST_PAGES, "Course of the last pages")):
        path = tmp_path.joinpath("data", *parts)
        if parts in present:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps([{"title": title, "url": "https://example.invalid/course"}]), encoding="utf-8")
        files.append(path)
    return files


@pytest.mark.parametrize(
    ("present", "titles"),
    [
        ((COURSERA_CATALOG, COURSERA_LAST_PAGES), ["Course of the catalog"]),
        ((COURSERA_LAST_PAGES,), ["Course of the last pages"]),
        ((COURSERA_CATALOG,), ["Course of the catalog"]),
        ((), []),
    ],
    ids=["both files: the catalog", "only the last pages: they stand in", "only the catalog", "no file: nothing loaded, and no reload loop"],
)
def test_coursera_loader_reads_the_first_path_that_exists(monkeypatch, tmp_path, present, titles):
    """The tab's own loader: the first path of the list that exists; a missing file still counts as loaded."""
    catalog, last_pages = _coursera_root(tmp_path, *present)
    monkeypatch.setattr(courses_tab, "COURSERA_DATA_PATHS", [catalog, last_pages])
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", {})
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", {})

    courses_tab.load_coursera_data()

    frame = courses_tab.ALL_COURSES_DATA["coursera"]
    assert (frame["title"].tolist() if "title" in frame.columns else []) == titles
    assert courses_tab.COURSES_DATA_LOADED["coursera"] is True


def test_coursera_names_the_catalog_first():
    """The order of the default list: the catalog, then the last pages as the fallback (T-393 reversed it)."""
    assert courses_tab.COURSERA_DATA_PATHS == [dashboard_utils.get_data_path(*COURSERA_CATALOG), dashboard_utils.get_data_path(*COURSERA_LAST_PAGES)]
    assert courses_tab.COURSERA_DATA_PATH == dashboard_utils.get_data_path(*COURSERA_CATALOG)


def test_the_catalog_etl_says_which_file_the_tab_reads_first():
    """T-445: the docstring of the ETL that writes the catalog told it the other way round (the tab preferred the last pages and fell back to the catalog)."""
    catalog, last_pages = (f"data/{'/'.join(parts)}" for parts in (COURSERA_CATALOG, COURSERA_LAST_PAGES))
    docstring = etl.__doc__
    assert docstring is not None

    assert etl.BASE_OUTPUT_DIR == f"data/{COURSERA_CATALOG[0]}"  # the ETL writes the catalog the tab reads first
    assert catalog in docstring and last_pages in docstring  # both files are named
    assert docstring.index(catalog) < docstring.index(last_pages)  # the catalog before the last pages
    assert "prefers this ETL's catalog" in docstring and "only without it" in docstring


def test_coursera_repository_reads_the_catalog_and_the_last_pages_only_without_it(monkeypatch, tmp_path):
    """The courses repository manager reads the same file first as the tab, and stands on the fallback only without the catalog."""
    catalog, last_pages = _coursera_root(tmp_path, COURSERA_CATALOG, COURSERA_LAST_PAGES)
    monkeypatch.setattr(dashboard_utils, "get_data_path", lambda *parts: str(tmp_path.joinpath("data", *parts)))

    assert create_courses_repository_manager().get("coursera")["title"].tolist() == ["Course of the catalog"]

    catalog.unlink()
    assert create_courses_repository_manager().get("coursera")["title"].tolist() == ["Course of the last pages"]

    last_pages.unlink()
    assert create_courses_repository_manager().is_available("coursera") is False


# --- The dates of Learning (T-444) -----------------------------------------------------------------------------
# A stamp names an instant (T-409), and the day of an instant depends on the clock: half past midnight on the 2nd of November in
# Madrid is still the 1st in UTC. The Coursera and Udemy tables painted the day of UTC; they read the day Spain lives now, as the
# Primera detección column does. The unified catalog dated a course by ``published``, ``date`` or ``last_updated``, names that no
# source writes, so «Fecha» was empty for every provider: it reads the stamp its catalog dates it by.
MADRID_NIGHT = "2026-11-01T23:30:00+00:00"  # half past midnight on the 2nd of November in Madrid, the 1st in UTC
# What a stamp nobody can read may carry: a text, and an address with a key. Both are made up for tests.
UNREADABLE = "yesterday, at https://example.invalid/watch?q=XQZNOTAREALKEYV"


def _one_course(title="A course", **fields):
    return pd.DataFrame([{"title": title, "url": "https://example.invalid/a"} | fields])  # an address made up for tests


def _debug_lines(caplog):
    return [record.getMessage() for record in caplog.records if record.name == courses_tab.logger.name]


def test_the_unified_catalog_dates_a_course_of_every_provider(monkeypatch):
    """T-444: «Fecha» was empty for every provider; a course is dated by the stamp its catalog carries, in the clock of Madrid."""
    frames = {key: pd.DataFrame() for key in courses_tab.ALL_COURSES_DATA} | {
        # As the loaders leave them: Coursera and Udemy with the instant in UTC, LinkedIn Learning with the stamp of the file.
        "coursera": _one_course("A Coursera course", scraped_at=pd.Timestamp(MADRID_NIGHT)),
        "udemy": _one_course("A Udemy course", scraped_at=pd.Timestamp(MADRID_NIGHT)),
        "linkedin_learning": _one_course("A LinkedIn Learning course", scraped_at=MADRID_NIGHT),
        "ms_skills": pd.DataFrame(MS_CREDENTIALS[:1]),  # 2026-07-22: the day its loader computed in Madrid
        "aws_skills": AWS_COURSES.iloc[:1],  # 2026-11-27
        "gcp_skills": pd.DataFrame([GCP_COURSES.iloc[0].to_dict() | {"detected_str": "2026-11-27 23:45"}]),  # with its hour: the day alone is shown
    }
    _stubbed_layout(monkeypatch, frames)

    dates = {course["provider"]: course["date"] for course in courses_tab.unified_catalog()}
    assert dates == {
        "Coursera": "2026-11-02",
        "Udemy": "2026-11-02",
        "LinkedIn Learning": "2026-11-02",
        "MS Certificación": "2026-07-22",
        "AWS": "2026-11-27",
        "Google Cloud": "2026-11-27",
    }
    header, rows = _table_texts(courses_tab._unified_view(None, False, 1)["content"].children[1])  # the page is its count line and the table
    assert header[-1] == "Fecha"
    assert [row[-1] for row in rows] == ["2026-11-02", "2026-11-02", "2026-11-02", "2026-07-22", "2026-11-27", "2026-11-27"]


def test_a_course_without_a_date_shows_na_in_the_unified_catalog(monkeypatch):
    """T-444: a course that no stamp dates shows "N/A", the word the other tables use, where its cell was empty."""
    frames = {key: pd.DataFrame() for key in courses_tab.ALL_COURSES_DATA} | {
        "coursera": _one_course("Without a stamp"),
        "ms_skills": pd.DataFrame([MS_CREDENTIALS[0] | {"detected_str": "N/A"}]),  # the loader fills a date it has not
    }
    _stubbed_layout(monkeypatch, frames)

    assert {course["provider"]: course["date"] for course in courses_tab.unified_catalog()} == {"Coursera": "N/A", "MS Certificación": "N/A"}
    assert [row[-1] for row in _table_texts(courses_tab._unified_view(None, False, 1)["content"].children[1])[1]] == ["N/A", "N/A"]


def test_a_stamp_that_names_no_moment_is_na_in_the_unified_catalog_and_one_debug_line(monkeypatch, caplog):
    """T-444: one line of debug says that a stamp names no moment, and never quotes it: a stamp is a text of the site."""
    frames = {key: pd.DataFrame() for key in courses_tab.ALL_COURSES_DATA} | {
        "linkedin_learning": _one_course("Unreadable", scraped_at=UNREADABLE),
        "coursera": _one_course("Readable", scraped_at=MADRID_NIGHT),
    }
    _stubbed_layout(monkeypatch, frames)

    with caplog.at_level(logging.DEBUG, logger=courses_tab.logger.name):
        dates = {course["title"]: course["date"] for course in courses_tab.unified_catalog()}

    assert dates == {"Readable": "2026-11-02", "Unreadable": "N/A"}
    lines = _debug_lines(caplog)
    assert lines == ["Debug (Courses): a stamp read by the unified catalog names no moment (ValueError): its cell shows N/A."]
    assert not [line for line in lines if "yesterday" in line or "example.invalid" in line or "XQZNOTAREALKEYV" in line]


@pytest.mark.parametrize("field", ["published", "date", "last_updated"])
def test_a_date_a_source_states_is_shown_as_it_came(field):
    """No source writes these names today; one that comes to write them has its day shown as before T-444."""
    assert courses_tab._normalize_course({"title": "A course", field: "2026-03-01"}, "Coursera")["date"] == "2026-03-01"


@pytest.mark.parametrize(
    "stamp,day",
    [
        (MADRID_NIGHT, "2026-11-02"),  # in November Spain is an hour ahead of UTC
        ("2026-07-21T22:30:00+00:00", "2026-07-22"),  # in summer, two hours ahead
        ("2026-11-01T22:30:00+00:00", "2026-11-01"),  # half past eleven at night in Madrid: still the 1st
        ("2026-07-21T21:30:00+00:00", "2026-07-21"),  # half past eleven at night in Madrid in summer: still the 21st
        ("2026-11-01T23:30:00Z", "2026-11-02"),  # as the models write it
        ("2026-11-01T23:30:00.123456+00:00", "2026-11-02"),  # with the fraction isoformat() writes when it is not zero
        ("2026-11-01 23:30:00", "2026-11-02"),  # a file of before T-409: without its zone, which is UTC
    ],
)
def test_the_coursera_and_udemy_tables_paint_the_day_in_the_clock_of_madrid(stamp, day):
    """T-444: the two tables took ``strftime`` of the stamp as it came, the day of UTC: from eleven to midnight in winter, the day before."""
    assert _table_texts(courses_tab.create_coursera_table(_one_course(scraped_at=stamp)))[1][0][-1] == day
    assert _table_texts(courses_tab.create_udemy_table(_one_course(scraped_at=stamp)))[1][0][-1] == day


@pytest.mark.parametrize("stamp", [None, float("nan"), "", "   ", "N/A"], ids=["none", "nan", "empty", "blank", "the tab's filler"])
def test_a_row_without_a_stamp_paints_na_and_says_nothing(caplog, stamp):
    """A row without a stamp is no news: "N/A" in both tables, and no line."""
    with caplog.at_level(logging.DEBUG, logger=courses_tab.logger.name):
        coursera = _table_texts(courses_tab.create_coursera_table(_one_course(scraped_at=stamp)))[1][0][-1]
        udemy = _table_texts(courses_tab.create_udemy_table(_one_course(scraped_at=stamp)))[1][0][-1]

    assert (coursera, udemy) == ("N/A", "N/A")
    assert _debug_lines(caplog) == []


def test_a_stamp_that_names_no_moment_paints_na_and_is_one_debug_line(caplog):
    """T-444: a stamp nobody can read painted its first ten characters; the cell reads "N/A" now and one line of debug says so, without quoting it."""
    with caplog.at_level(logging.DEBUG, logger=courses_tab.logger.name):
        coursera = _table_texts(courses_tab.create_coursera_table(_one_course(scraped_at=UNREADABLE)))[1][0][-1]
        udemy = _table_texts(courses_tab.create_udemy_table(_one_course(scraped_at=UNREADABLE)))[1][0][-1]

    assert (coursera, udemy) == ("N/A", "N/A")
    lines = _debug_lines(caplog)
    assert lines == [
        "Debug (Courses): a stamp read by the Coursera table names no moment (ValueError): its cell shows N/A.",
        "Debug (Courses): a stamp read by the Udemy table names no moment (ValueError): its cell shows N/A.",
    ]
    assert not [line for line in lines if "yesterday" in line or "example.invalid" in line or "XQZNOTAREALKEYV" in line]


@pytest.mark.parametrize("value", [None, float("nan"), "", "   "], ids=["none", "nan", "empty text", "blank text"])
def test_an_empty_value_of_the_coursera_cells_reads_na_like_a_missing_key(value):
    """T-444: ``row.get(key, "N/A")`` filled a missing key alone; a value the catalog left empty left the cell blank."""
    keys = ("institution", "subject", "language", "duration")
    empty = pd.DataFrame([{"title": "A course", "url": "https://example.invalid/a"} | dict.fromkeys(keys, value)])  # an address made up for tests
    missing = empty.drop(columns=list(keys))

    assert _table_texts(courses_tab.create_coursera_table(empty))[1][0][1:5] == ["N/A"] * 4
    assert _table_texts(courses_tab.create_coursera_table(missing))[1][0][1:5] == ["N/A"] * 4


def test_a_value_of_the_coursera_cells_is_shown_as_it_came():
    row = {"title": "A course", "url": "https://example.invalid/a", "institution": "Inst", "subject": "Data Science", "language": "English", "duration": "2 hours"}  # an address made up for tests

    assert _table_texts(courses_tab.create_coursera_table(pd.DataFrame([row])))[1][0][1:5] == ["Inst", "Data Science", "English", "2 hours"]
