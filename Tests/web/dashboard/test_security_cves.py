"""«Últimos CVE» in the Security tab (T-261): the latest CVEs of ``nvd_cve_latest.json`` behind a severity filter.

The file is what ``src/etl/intelligence/nvd_cve_etl.py`` writes: a list of records shaped like ``_cve`` below, at most one page of 50, the
newest CVEs of a three-day window. The tab reads it again on every render. A missing file is the state before the ETL's first successful run:
it draws the empty state and logs nothing, as a file that does not exist yet should.

The filter is a minimum: «Alta» shows the critical ones too. The default is «Alta» — what the tab is for is what deserves a look, and it is
the bar its OSV section already uses (advisories of high or above).

Fixtures only: nothing under ``data/`` is read or written.
"""

from __future__ import annotations

import json
import logging

import dash
import pytest
from dash import html

from src.web.dashboard.components import security_tab

LOGGER = security_tab.__name__
OUTPUT = "security-cve-results.children"


def _cve(number, severity="HIGH", score=7.5, published="2026-12-01T13:45:10.000"):
    """A record as the ETL's ``transform`` writes it, field for field."""
    cve_id = f"CVE-2026-{number}"
    return {
        "id": cve_id,
        "title": f"[{severity}] {cve_id}: CVSS {score}",
        "published": published,
        "lastModified": published,
        "vulnStatus": "Analyzed",
        "description": "A flaw in Example Server lets a remote attacker read memory.",
        "cvss_score": score,
        "severity": severity,
        "data_type": "cve",
        "content_type": "CVE",
        "url": f"https://nvd.nist.gov/vuln/detail/{cve_id}",
        "region": "Global",
    }


# Out of order on purpose: the tab sorts them. 1005 was published before its analysis (no CVSS yet); 1006 carries the score of a secondary
# source, which NVD did not turn into a label — both are in the old production file.
FEED = [
    _cve(1003, "MEDIUM", 5.3, "2026-12-01T11:30:00.000"),
    _cve(1001, "CRITICAL", 9.8, "2026-12-01T13:45:10.000"),
    _cve(1005, "UNKNOWN", 0.0, "2026-12-01T09:00:00.000"),
    _cve(1002, "HIGH", 8.1, "2026-12-01T12:00:00.000"),
    _cve(1006, "UNKNOWN", 8.6, "2026-12-01T08:00:00.000"),
    _cve(1004, "LOW", 3.1, "2026-12-01T10:00:00.000"),
]
BY_TIME = ["CVE-2026-1001", "CVE-2026-1002", "CVE-2026-1003", "CVE-2026-1004", "CVE-2026-1005", "CVE-2026-1006"]


def _feed_path(tmp_path):
    return tmp_path / "data" / security_tab.NVD_DATA_FILE


def _point_at(tmp_path, monkeypatch, text=None):
    """Read the tab's files from ``tmp_path``, where the NVD file holds ``text`` (absent when ``None``)."""
    if text is not None:
        path = _feed_path(tmp_path)
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(security_tab, "get_project_root", lambda: str(tmp_path))


def _write(tmp_path, monkeypatch, records):
    _point_at(tmp_path, monkeypatch, json.dumps(records))


def _ids(records):
    return [record["id"] for record in records]


def _nodes(component):
    """Yield the component, each element of a list and every descendant, strings included, in document order."""
    if isinstance(component, (list, tuple)):
        for item in component:
            yield from _nodes(item)
        return
    yield component
    children = getattr(component, "children", None)
    if children is not None:
        yield from _nodes(children)


def _texts(component) -> str:
    """Every string of the tree, one per line: a component's ``repr`` is cut short and cannot be searched."""
    return "\n".join(str(node) for node in _nodes(component) if isinstance(node, str))


def _find(component, target_id):
    return next((node for node in _nodes(component) if getattr(node, "id", None) == target_id), None)


def _tab(tmp_path, monkeypatch, records=None):
    """The whole tab over a feed (``None``: no file)."""
    if records is None:
        _point_at(tmp_path, monkeypatch)
    else:
        _write(tmp_path, monkeypatch, records)
    return security_tab.render_security_tab()


class TestTheFile:
    def test_a_missing_file_is_empty_and_logs_nothing(self, tmp_path, monkeypatch, caplog):
        _point_at(tmp_path, monkeypatch)
        with caplog.at_level(logging.DEBUG, logger=LOGGER):
            assert security_tab._load_cves() == []
        assert caplog.records == []

    def test_an_empty_file_is_empty(self, tmp_path, monkeypatch):
        _write(tmp_path, monkeypatch, [])
        assert security_tab._load_cves() == []

    def test_a_broken_file_is_empty_and_warns_once(self, tmp_path, monkeypatch, caplog):
        _point_at(tmp_path, monkeypatch, "{not json")
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            assert security_tab._load_cves() == []
        assert [record.levelno for record in caplog.records] == [logging.WARNING]

    def test_the_file_holds_a_list_and_anything_else_is_empty(self, tmp_path, monkeypatch, caplog):
        _point_at(tmp_path, monkeypatch, json.dumps({"items": FEED}))
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            assert security_tab._load_cves() == []
        assert [record.levelno for record in caplog.records] == [logging.WARNING]

    def test_the_records_are_returned_as_the_etl_wrote_them(self, tmp_path, monkeypatch):
        _write(tmp_path, monkeypatch, FEED)
        assert security_tab._load_cves() == FEED

    def test_a_record_without_a_well_formed_cve_id_is_left_out(self, tmp_path, monkeypatch, caplog):
        """The id builds the link to NVD: nothing that is not a CVE id reaches an ``href``."""
        kept = FEED[0]
        without_id = {"id": "Unknown CVE", "severity": "CRITICAL", "cvss_score": 9.8, "published": "2026-12-01T00:00:00.000"}
        _write(tmp_path, monkeypatch, [kept, without_id, "a string", {**FEED[1], "id": "CVE-2026-1"}, {**FEED[2], "id": "CVE-2026-1234<img>"}])
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            assert _ids(security_tab._load_cves()) == [kept["id"]]
        assert len(caplog.records) == 1 and caplog.records[0].levelno == logging.WARNING


class TestSeverity:
    @pytest.mark.parametrize(
        ("record", "rank"),
        [
            (_cve(1, "CRITICAL", 9.8), 4),
            (_cve(2, "HIGH", 7.0), 3),
            (_cve(3, "medium", 5.0), 2),  # the label as NVD writes it, whatever its case
            (_cve(4, "LOW", 0.1), 1),
            (_cve(5, "UNKNOWN", 8.6), 3),  # scored by a secondary source: placed where CVSS puts that score
            (_cve(6, "UNKNOWN", 4.7), 2),
            (_cve(7, "UNKNOWN", 0.0), 0),  # published before its analysis
            (_cve(8, "UNKNOWN", None), 0),
            ({"id": "CVE-2026-9"}, 0),
            (_cve(10, "HIGH", "n/a"), 3),  # the label decides when the score is not a number
            (_cve(11, "UNKNOWN", True), 0),  # a boolean is not a score
        ],
        ids=["critical", "high", "medium-lower", "low", "unknown-8.6", "unknown-4.7", "unknown-unrated", "unknown-none", "no-fields", "high-bad-score", "bool-score"],
    )
    def test_each_record_gets_a_rank(self, record, rank):
        assert security_tab._severity_rank(record) == rank

    @pytest.mark.parametrize(("rank", "label"), [(4, "Crítica"), (3, "Alta"), (2, "Media"), (1, "Baja"), (0, "Sin puntuar")])
    def test_the_label_is_spanish(self, rank, label):
        assert security_tab._severity_label(rank) == label


class TestTheFilter:
    def test_the_default_is_high(self):
        assert security_tab.DEFAULT_MIN_SEVERITY == "high"

    @pytest.mark.parametrize(
        ("minimum", "expected"),
        [
            ("critical", ["CVE-2026-1001"]),
            ("high", ["CVE-2026-1001", "CVE-2026-1002", "CVE-2026-1006"]),
            ("medium", ["CVE-2026-1001", "CVE-2026-1002", "CVE-2026-1003", "CVE-2026-1006"]),
            ("low", ["CVE-2026-1001", "CVE-2026-1002", "CVE-2026-1003", "CVE-2026-1004", "CVE-2026-1006"]),
            ("all", BY_TIME),  # the only value that shows the ones NVD has not rated yet
            (None, ["CVE-2026-1001", "CVE-2026-1002", "CVE-2026-1006"]),  # no choice is the default
            ("nonsense", ["CVE-2026-1001", "CVE-2026-1002", "CVE-2026-1006"]),  # so is a value the control does not offer
        ],
    )
    def test_each_value_shows_its_severity_and_above_newest_first(self, minimum, expected):
        assert _ids(security_tab._filter_cves(FEED, minimum)) == expected

    def test_a_record_without_a_readable_date_goes_last(self):
        feed = [_cve(1, "LOW", 1.0, "yesterday"), _cve(2, "LOW", 1.0, "2026-12-01T10:00:00.000Z"), {**_cve(3, "LOW", 1.0), "published": None}]
        ids = _ids(security_tab._filter_cves(feed, "all"))
        assert ids[0] == "CVE-2026-2" and sorted(ids[1:]) == ["CVE-2026-1", "CVE-2026-3"]

    def test_an_empty_feed_is_empty(self):
        assert security_tab._filter_cves([], "all") == []


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("2026-12-01T13:45:10.000", "1 dic 2026 13:45 UTC"),  # the form NVD writes: no zone, UTC by definition
        ("2026-05-31T00:16:33.740Z", "31 may 2026 00:16 UTC"),
        ("2026-11-30T17:26:06+00:00", "30 nov 2026 17:26 UTC"),
        ("2026-11-30T17:26:06", "30 nov 2026 17:26 UTC"),
        ("", "—"),
        (None, "—"),
        ("yesterday", "—"),
    ],
)
def test_the_date_reads_in_spanish(raw, shown):
    assert security_tab._format_cve_date(raw) == shown


class TestTheSection:
    def test_it_sits_between_the_exploited_and_the_news(self, tmp_path, monkeypatch):
        strings = [node for node in _nodes(_tab(tmp_path, monkeypatch, FEED)) if isinstance(node, str)]

        def heading(prefix):
            return strings.index(next(text for text in strings if text.startswith(prefix)))

        exploited, latest, news = heading("🔴 Vulnerabilidades explotadas"), strings.index("Últimos CVE"), heading("📰 Noticias de seguridad")
        assert exploited < latest < news

    def test_the_control_offers_the_five_values_in_spanish_and_opens_on_alta(self, tmp_path, monkeypatch):
        tab = _tab(tmp_path, monkeypatch, FEED)
        select = _find(tab, "security-cve-severity")
        assert select is not None
        assert [(option["label"], option["value"]) for option in select.options] == [("Crítica", "critical"), ("Alta", "high"), ("Media", "medium"), ("Baja", "low"), ("Todas", "all")]
        assert select.value == "high"
        assert "Severidad mínima" in _texts(tab)

    def test_every_id_carries_the_tab_slug(self, tmp_path, monkeypatch):
        ids = {getattr(node, "id", None) for node in _nodes(_tab(tmp_path, monkeypatch, FEED)) if getattr(node, "id", None)}
        assert {"security-cve-severity", "security-cve-results"} <= ids

    def test_the_default_view_shows_the_severe_ones_linked_to_nvd(self, tmp_path, monkeypatch):
        tab = _tab(tmp_path, monkeypatch, FEED)
        results = _find(tab, "security-cve-results")
        links = {node.children: node.href for node in _nodes(results) if isinstance(node, html.A)}
        assert links == {cve_id: f"https://nvd.nist.gov/vuln/detail/{cve_id}" for cve_id in ("CVE-2026-1001", "CVE-2026-1002", "CVE-2026-1006")}
        assert all(node.target == "_blank" for node in _nodes(results) if isinstance(node, html.A))
        text = _texts(tab)
        for expected in ("Mostrando 3 de 6", "1 dic 2026 13:45 UTC", "CVSS 9,8", "CVSS 8,1", "A flaw in Example Server lets a remote attacker read memory."):
            assert expected in text, expected
        for hidden in ("CVE-2026-1003", "CVE-2026-1004", "CVE-2026-1005", "Media", "Baja", "Sin puntuar"):
            assert hidden not in text, hidden

    def test_every_column_is_in_spanish(self, tmp_path, monkeypatch):
        headers = [node.children for node in _nodes(_tab(tmp_path, monkeypatch, FEED)) if isinstance(node, html.Th)]
        assert headers[-4:] == ["Severidad", "CVE", "Fecha de publicación", "Resumen"]

    def test_the_id_and_the_date_stay_on_one_line(self, tmp_path, monkeypatch):
        rows = [node for node in _nodes(_find(_tab(tmp_path, monkeypatch, FEED), "security-cve-results")) if isinstance(node, html.Tr) and isinstance(node.children[0], html.Td)]
        assert len(rows) == 3
        assert all([getattr(cell, "className", None) for cell in row.children[1:3]] == ["text-nowrap", "text-nowrap"] for row in rows)
        assert getattr(rows[0].children[0], "className", None) is None and getattr(rows[0].children[3], "className", None) is None  # the summary wraps

    def test_a_long_description_is_cut_at_a_word_and_kept_whole_in_its_title(self):
        long_text = " ".join(f"word{i}" for i in range(200))
        results = security_tab._render_cve_results([{**_cve(1, "CRITICAL", 9.8), "description": long_text}], "critical")
        small = next(node for node in _nodes(results) if isinstance(node, html.Small) and "word0" in str(node.children))
        shown = small.children
        assert shown.endswith("…") and len(shown) <= security_tab.DESCRIPTION_CHARS + 1
        assert "word0 word1" in shown and shown[:-1].split()[-1] in long_text  # whole words only
        assert small.title == long_text

    def test_the_description_nvd_leaves_empty_reads_in_spanish(self):
        text = _texts(security_tab._render_cve_results([{**_cve(1), "description": "No description available."}, {**_cve(2), "description": ""}], "all"))
        assert text.count("Sin descripción.") == 2

    def test_nothing_matching_the_filter_says_so(self):
        text = _texts(security_tab._render_cve_results([_cve(1, "LOW", 1.0)], "critical"))
        assert "Ningún CVE con esta severidad." in text

    @pytest.mark.parametrize("records", [None, []], ids=["no-file", "empty-file"])
    def test_the_empty_state_when_there_is_nothing_to_show(self, tmp_path, monkeypatch, records):
        tab = _tab(tmp_path, monkeypatch, records)
        text = _texts(tab)
        assert "Últimos CVE" in text and "Sin datos todavía" in text
        assert "Mostrando" not in text and "Ningún CVE" not in text
        assert _find(tab, "security-cve-severity") is not None  # the control stays: a callback whose Input is gone never fires again

    def test_the_unrated_ones_say_so_under_todas(self, tmp_path, monkeypatch):
        text = _texts(security_tab._render_cve_results(FEED, "all"))
        assert "Sin puntuar" in text and "Mostrando 6 de 6" in text and "CVSS 8,6" in text


class TestTheCallback:
    def _app(self, tmp_path, monkeypatch, records=FEED):
        _write(tmp_path, monkeypatch, records)
        app = dash.Dash("test-security-cves")
        app.layout = html.Div(id="root")
        security_tab.register_security_callbacks(app)
        return app

    def _choose(self, app, value):
        """POST the callback as the browser does when the select changes; return the results as the renderer receives them, as text."""
        callback = next(cb for cb in app._callback_list if cb["output"] == OUTPUT)
        assert callback["prevent_initial_call"] is True
        assert [(spec["id"], spec["property"]) for spec in callback["inputs"]] == [("security-cve-severity", "value")]
        body = {"output": OUTPUT, "outputs": {"id": "security-cve-results", "property": "children"}, "inputs": [{"id": "security-cve-severity", "property": "value", "value": value}], "changedPropIds": ["security-cve-severity.value"], "state": []}
        response = app.server.test_client().post("/_dash-update-component", json=body)
        assert response.status_code == 200, response.get_data(as_text=True)[-800:]
        return json.dumps(response.get_json()["response"]["security-cve-results"]["children"], ensure_ascii=False)

    def test_the_results_have_one_writer(self, tmp_path, monkeypatch):
        app = self._app(tmp_path, monkeypatch)
        assert [cb["output"] for cb in app._callback_list] == [OUTPUT]

    def test_choosing_a_severity_redraws_the_list(self, tmp_path, monkeypatch):
        app = self._app(tmp_path, monkeypatch)
        everything = self._choose(app, "all")
        assert all(cve_id in everything for cve_id in BY_TIME) and "Mostrando 6 de 6" in everything
        critical = self._choose(app, "critical")
        assert "CVE-2026-1001" in critical and "Mostrando 1 de 6" in critical
        assert "CVE-2026-1002" not in critical and "CVE-2026-1003" not in critical
        assert "https://nvd.nist.gov/vuln/detail/CVE-2026-1001" in critical

    def test_a_value_the_control_does_not_offer_falls_back_to_the_default(self, tmp_path, monkeypatch):
        html_out = self._choose(self._app(tmp_path, monkeypatch), "")
        assert "CVE-2026-1001" in html_out and "CVE-2026-1003" not in html_out

    def test_an_empty_file_answers_the_empty_state(self, tmp_path, monkeypatch):
        html_out = self._choose(self._app(tmp_path, monkeypatch, []), "all")
        assert "Sin datos todavía" in html_out

    def test_it_is_registered_in_the_dashboard(self):
        from src.web.dashboard.app import app

        assert OUTPUT in [cb["output"] for cb in app._callback_list]
