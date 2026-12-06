"""Tests for the mi-stack EOL radar ETL (src/etl/github/stack_eol_etl.py).

All parsing/normalization tests run against fixture payloads captured from
https://endoflife.date/api/v1/products/{slug} (2026-09-10, trimmed to a
representative subset) — no live network access. Day math freezes "today" at
2026-09-10 so the expected deltas are stable:

    python 3.14 eol 2030-10-31 -> +1512d   python 3.13 eol 2029-10-31 -> +1147d
    ubuntu 26.04 eol 2031-05-29 -> +1722d  ubuntu 25.10 eol 2026-07-01 -> -71d (past)
    debian 13 eol 2030-06-30 -> +1383d     debian 12 eol 2028-06-30 -> +659d

The end of a run is pinned through ``main()`` in ``TestTheEndOfTheRun``, with no network and a stand-in for the
alert-rule sync: not one tracked product answering with a cycle ends the run with a ``RuntimeError`` and touches
no data file, nor the alert rules (it used to exit 0); a partial run ends as it always did. An alert store that
cannot be read or written ends the run the same way, before anything is saved (T-386: it used to log a warning and
end with exit 0). The only file a failed run leaves is its own run summary, saying that it failed, as every ETL
leaves one.

The run summary is read by the Metrics tab under ``data/<component>/output/`` only. This ETL used to write it
beside its data files, where nothing read it, so it was never in the history of the tab. It now writes it there
too, as ``BaseETL`` does (a dated file and its ``run_summary_latest.json`` twin, the same fields), and keeps the
file beside the data files.

A refusal (403, 404) is pinned at three levels, and never by its number of attempts, which is the shared retry's policy
(``Tests/unit/test_retry.py``): the refusal leaves ``_fetch_product`` as the HTTP error ``requests`` raises for it; the run
counts one failed reading per refused product and logs it once (a 403 keeps the product tracked with its error, a 404 marks
it as no longer tracked); and as a process the script exits 1 and keeps every previous file when nothing was read, and exits
0, saves and syncs the alert rules when some products answered. The processes run with ``requests.get`` replaced before a
request leaves and the project root under ``tmp_path``; nothing else is doubled.
"""

import json
import logging
import os
import shutil
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
import requests

from src.alerts import rules_store
from src.etl.github import stack_eol_etl as etl
from src.etl.github.stack_eol_etl import (
    MAX_CYCLES_PER_PRODUCT,
    STACK_EOL_PRODUCTS,
    days_until,
    eol_badge,
    fetch_stack_eol,
    nearest_eol,
    normalize_cycles,
    normalize_product,
    parse_iso_date,
    save_stack_eol,
)
from Tests.etl import etl_log_types_support as s

NOW = date(2026, 9, 10)
REPO_ROOT = Path(__file__).resolve().parents[2]

# The real alert-rule sync, taken once at import: the fixture ``last_good`` replaces the module's attribute with a stand-in, and
# one test runs the real one over a file of its own under ``tmp_path``.
_REAL_SYNC = rules_store.sync_stack_eol_rules


@pytest.fixture(autouse=True)
def alert_rules_under_the_tmp_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """No test of this file reaches the real alert rules: the store resolves its default file under the tmp root.

    ``stack_eol_etl.main()`` syncs the rules with no file named, so the store takes ``data/alerts/rules.json`` of the project
    root it resolves on its own (``rules_store.get_project_root``, which a double of the module's ``get_project_root`` does not
    cover). The tests that run ``main()`` replace the sync with a stand-in; with this guard a run that forgot to would still
    write inside ``tmp_path``, as ``Tests/dashboard/test_notifications_tab.py`` has it.
    """
    monkeypatch.setattr(rules_store, "get_project_root", lambda: str(tmp_path))
    return tmp_path / "data" / "alerts" / "rules.json"


def test_the_alert_rules_of_every_test_are_under_the_tmp_root(alert_rules_under_the_tmp_root: Path, tmp_path: Path):
    """The guard above, checked: the file the store takes by default is under ``tmp_path``, and so is where a write lands."""
    assert rules_store.default_rules_file() == alert_rules_under_the_tmp_root == tmp_path / "data" / "alerts" / "rules.json"
    rules_store.save_rules([{"id": "probe"}])  # it raises when the write fails; it answers nothing
    assert rules_store.load_rules() == [{"id": "probe"}]
    assert [path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*") if path.is_file()] == ["data/alerts/rules.json"]


# Captured from https://endoflife.date/api/v1/products/python (2026-09-10),
# trimmed to 3 cycles — enough to prove only the 2 newest are kept.
PYTHON_V1 = {
    "schema_version": "1.2.1",
    "generated_at": "2026-09-10T08:47:46+00:00",
    "result": {
        "name": "python",
        "label": "Python",
        "category": "lang",
        "releases": [
            {
                "name": "3.14",
                "codename": None,
                "label": "3.14",
                "releaseDate": "2025-10-07",
                "isLts": False,
                "ltsFrom": None,
                "isEoas": False,
                "eoasFrom": "2027-10-01",
                "isEol": False,
                "eolFrom": "2030-10-31",
                "isMaintained": True,
                "latest": {"name": "3.14.7", "date": "2026-08-05", "link": "https://www.python.org/downloads/release/python-3147/"},
                "custom": {"pep": "PEP-0745"},
            },
            {
                "name": "3.13",
                "codename": None,
                "label": "3.13",
                "releaseDate": "2024-10-07",
                "isLts": False,
                "ltsFrom": None,
                "isEoas": False,
                "eoasFrom": "2026-10-01",
                "isEol": False,
                "eolFrom": "2029-10-31",
                "isMaintained": True,
                "latest": {"name": "3.13.15", "date": "2026-08-05", "link": "https://www.python.org/downloads/release/python-31315/"},
            },
            {
                "name": "3.12",
                "codename": None,
                "label": "3.12",
                "releaseDate": "2023-10-02",
                "isLts": False,
                "ltsFrom": None,
                "eoasFrom": "2025-04-02",
                "eolFrom": "2028-10-31",
                "isMaintained": True,
                "latest": {"name": "3.12.14", "date": "2026-08-12", "link": "https://www.python.org/downloads/release/python-31214/"},
            },
        ],
    },
}

# Captured from https://endoflife.date/api/v1/products/ubuntu (2026-09-10):
# the newest cycle is fine until 2031 but the interim 25.10 cycle is already
# past EOL — the "nearest EOL" logic must prefer the future date.
UBUNTU_V1 = {
    "result": {
        "name": "ubuntu",
        "label": "Ubuntu",
        "releases": [
            {
                "name": "26.04",
                "codename": "Resolute Raccoon",
                "label": "26.04 'Resolute Raccoon' (LTS)",
                "releaseDate": "2026-04-23",
                "isLts": True,
                "ltsFrom": None,
                "eoasFrom": "2031-05-29",
                "eolFrom": "2031-05-29",
                "isMaintained": True,
                "latest": {"name": "26.04.1", "date": "2026-08-31", "link": "https://wiki.ubuntu.com/ResoluteRaccoon/ReleaseNotes/"},
            },
            {
                "name": "25.10",
                "codename": "Questing Quokka",
                "label": "25.10 'Questing Quokka'",
                "releaseDate": "2025-10-09",
                "isLts": False,
                "ltsFrom": None,
                "eoasFrom": "2026-07-01",
                "eolFrom": "2026-07-01",
                "isMaintained": False,
                "latest": {"name": "25.10", "date": "2025-10-09", "link": "https://wiki.ubuntu.com/QuestingQuokka/ReleaseNotes/"},
            },
            {
                "name": "25.04",
                "codename": "Plucky Puffin",
                "label": "25.04 'Plucky Puffin'",
                "releaseDate": "2025-04-17",
                "isLts": False,
                "eoasFrom": "2026-01-17",
                "eolFrom": "2026-01-17",
                "isMaintained": False,
                "latest": {"name": "25.04", "date": "2025-04-17"},
            },
        ],
    },
}


class TestParseIsoDate:
    """API date-field coercion."""

    def test_valid(self):
        assert parse_iso_date("2030-06-30") == "2030-06-30"

    def test_invalid_values(self):
        assert parse_iso_date(None) is None
        assert parse_iso_date(False) is None
        assert parse_iso_date(True) is None
        assert parse_iso_date("soon") is None
        assert parse_iso_date("") is None


class TestDaysUntil:
    """Day-delta math against a frozen reference date."""

    def test_future_and_past(self):
        assert days_until("2030-06-30", NOW) == 1389
        assert days_until("2026-07-01", NOW) == -71

    def test_unknown(self):
        assert days_until(None, NOW) is None
        assert days_until("garbage", NOW) is None


class TestNormalizeCycles:
    """v1 release-cycle normalization."""

    def test_keeps_two_newest_only(self):
        cycles = normalize_cycles(PYTHON_V1["result"]["releases"], NOW)
        assert len(cycles) == MAX_CYCLES_PER_PRODUCT == 2
        assert [c["cycle"] for c in cycles] == ["3.14", "3.13"]  # 3.12 dropped

    def test_field_mapping(self):
        cycle = normalize_cycles(PYTHON_V1["result"]["releases"], NOW)[0]
        assert cycle["cycle"] == "3.14"
        assert cycle["release_name"] == "3.14"
        assert cycle["release_date"] == "2025-10-07"
        assert cycle["latest_release"] == "3.14.7"
        assert cycle["latest_release_date"] == "2026-08-05"
        assert cycle["eol"] == "2030-10-31"
        assert cycle["support"] == "2027-10-01"  # v1 eoasFrom
        assert cycle["lts_from"] is None
        assert cycle["is_lts"] is False
        assert cycle["is_maintained"] is True
        assert cycle["days_to_eol"] == 1512

    def test_unordered_input_is_sorted_by_release_date(self):
        releases = list(reversed(PYTHON_V1["result"]["releases"]))
        assert [c["cycle"] for c in normalize_cycles(releases, NOW)] == ["3.14", "3.13"]

    def test_degenerate_cycle_fields(self):
        cycles = normalize_cycles([{"name": "nightly", "releaseDate": "2026-01-01", "eolFrom": None, "latest": None}], NOW)
        assert cycles[0]["latest_release"] == ""
        assert cycles[0]["latest_release_date"] is None
        assert cycles[0]["eol"] is None
        assert cycles[0]["days_to_eol"] is None


class TestNearestEol:
    """Most-actionable EOL selection across a product's kept cycles."""

    def test_prefers_soonest_future_over_past(self):
        """Ubuntu 26.04 (2031) must win over the already-EOL 25.10 (2026-07)."""
        cycles = normalize_cycles(UBUNTU_V1["result"]["releases"], NOW)
        assert nearest_eol(cycles, NOW) == ("2031-05-29", 1722)

    def test_all_past_takes_most_recent(self):
        cycles = [
            {"eol": "2026-07-01"},
            {"eol": "2026-08-31"},
        ]
        assert nearest_eol(cycles, NOW) == ("2026-08-31", -10)

    def test_no_dates(self):
        assert nearest_eol([{"eol": None}, {}], NOW) == (None, None)
        assert nearest_eol([], NOW) == (None, None)


class TestNormalizeProduct:
    """Full v1 envelope to persisted product record."""

    def test_python_record(self):
        record = normalize_product(PYTHON_V1, {"product": "python", "label": "Python", "role": "adjacent"}, NOW)
        assert record["product"] == "python"
        assert record["label"] == "Python"
        assert record["tracked"] is True
        assert len(record["cycles"]) == 2
        # 3.13's 2029-10-31 is the sooner future EOL of the two kept cycles.
        assert record["nearest_eol"] == "2029-10-31"
        assert record["days_to_eol"] == 1147

    def test_label_falls_back_to_registry(self):
        payload = {"result": {"releases": []}}
        record = normalize_product(payload, {"product": "debian", "label": "Debian", "role": "adjacent"}, NOW)
        assert record["label"] == "Debian"
        assert record["cycles"] == []
        assert record["nearest_eol"] is None
        assert record["days_to_eol"] is None


class TestEolBadge:
    """Badge-tier mapping: red <90d/past, orange <180d, white fine/no date, dash untracked."""

    @pytest.mark.parametrize(
        "days,expected",
        [(-71, ("🔴", "critical")), (-1, ("🔴", "critical")), (0, ("🔴", "critical")), (89, ("🔴", "critical")), (90, ("🟠", "expiring")), (179, ("🟠", "expiring")), (180, ("⚪", "ok")), (1722, ("⚪", "ok"))],
    )
    def test_tracked_days(self, days, expected):
        assert eol_badge({"tracked": True, "days_to_eol": days}) == expected

    def test_tracked_no_date_is_ok(self):
        assert eol_badge({"tracked": True, "days_to_eol": None}) == ("⚪", "ok")

    def test_untracked(self):
        assert eol_badge({"tracked": False, "days_to_eol": None}) == ("➖", "untracked")
        assert eol_badge({}) == ("➖", "untracked")


class TestFetchStackEol:
    """Per-product resilience and zero-network untracked entries."""

    @pytest.fixture
    def fetched(self, monkeypatch):
        """Patch the HTTP fetcher with canned payloads; record every call."""
        from src.etl.github import stack_eol_etl as etl

        calls: list[str] = []

        def _fake(product):
            calls.append(product)
            if product == "python":
                raise requests.RequestException("boom")
            return {"debian": {"result": {"label": "Debian", "releases": PYTHON_V1["result"]["releases"]}}, "ubuntu": UBUNTU_V1}[product]

        monkeypatch.setattr(etl, "_fetch_product", _fake)
        monkeypatch.setattr(etl.time, "sleep", lambda _s: None)
        products, stats = fetch_stack_eol(now=NOW)
        return products, stats, calls

    def test_untracked_services_never_hit_the_network(self, fetched):
        _products, _stats, calls = fetched
        # Only the fetchable adjacents are requested — the six mi-stack
        # services (fetch: False) must never touch the API.
        assert set(calls) == {"debian", "ubuntu", "python"}
        untracked = {cfg["product"] for cfg in STACK_EOL_PRODUCTS if not cfg.get("fetch")}
        assert untracked and not (untracked & set(calls))

    def test_failure_isolated_per_product(self, fetched):
        products, stats, _calls = fetched
        by_slug = {p["product"]: p for p in products}
        assert len(products) == 9  # full registry emitted regardless
        assert stats["products_ok"] == 2
        assert "python" in stats["errors"]
        failed = by_slug["python"]
        assert failed["tracked"] is True
        assert failed["cycles"] == []
        assert failed["days_to_eol"] is None
        assert failed["error"] == "RequestException"  # what error_text says of a request error: its type alone (T-410)

    def test_untracked_records_shape(self, fetched):
        products, _stats, _calls = fetched
        n8n = next(p for p in products if p["product"] == "n8n")
        assert n8n["tracked"] is False
        assert n8n["cycles"] == []
        assert n8n["nearest_eol"] is None
        assert n8n["days_to_eol"] is None

    def test_http_404_means_untracked(self, monkeypatch):
        from types import SimpleNamespace

        from src.etl.github import stack_eol_etl as etl

        def _fake(_product):
            raise requests.HTTPError("404 Client Error", response=SimpleNamespace(status_code=404))

        monkeypatch.setattr(etl, "_fetch_product", _fake)
        monkeypatch.setattr(etl.time, "sleep", lambda _s: None)
        products, stats = fetch_stack_eol(now=NOW)
        assert stats["products_ok"] == 0
        assert all(p["tracked"] is False for p in products)
        assert all(p.get("error") == "not tracked by endoflife.date" for p in products if p.get("error"))

    # A refusal as ``requests`` gives it, a 403 or a 404: what the module does with it, at the level of the fetch and of the run. Its number of
    # attempts is the shared retry's policy (Tests/unit/test_retry.py) and is pinned there, not here.

    @pytest.mark.parametrize("status", [403, 404])
    def test_a_refused_product_leaves_the_fetch_as_it_came(self, monkeypatch, status):
        """The refusal reaches the module as the HTTP error ``requests`` raises for it, the response attached: what it means is the module's call, not the retry's."""
        asked = _serve(monkeypatch, {}, _response(status=status))

        with pytest.raises(requests.HTTPError) as refused:
            etl._fetch_product("debian")

        assert asked and set(asked) == {"debian"}  # the product is asked; how many times is not this module's to pin
        assert refused.value.response is not None and refused.value.response.status_code == status

    @pytest.mark.parametrize(
        "status, tracked, error, level, line",
        [
            (403, True, "HTTP 403", "ERROR", "HTTP 403 fetching {product}: HTTPError 403"),
            (404, False, "not tracked by endoflife.date", "WARNING", "{product} is no longer tracked by endoflife.date"),
        ],
        ids=["403-refused", "404-no-longer-tracked"],
    )
    def test_a_refused_product_is_one_failed_reading_counted_and_logged_once(self, monkeypatch, caplog, no_waiting, status, tracked, error, level, line):
        """However many times the product was asked, a refused product is one failed reading: one entry for the run summary and one line in the log; and the run goes on to the last product. The module tells the two apart."""
        fetchable = [cfg["product"] for cfg in STACK_EOL_PRODUCTS if cfg.get("fetch")]
        _serve(monkeypatch, {}, _response(status=status))

        with caplog.at_level("WARNING", logger=etl.logger.name):
            products, stats = fetch_stack_eol(now=NOW)

        by_slug = {product["product"]: product for product in products}
        assert [(by_slug[product]["tracked"], by_slug[product].get("error")) for product in fetchable] == [(tracked, error)] * len(fetchable)
        assert (stats["products_ok"], stats["products_tracked_expected"]) == (0, len(fetchable)) and list(stats["errors"]) == fetchable
        assert [(detail["type"], detail.get("context")) for detail in stats["errors_detail"]] == [("HTTPError", {"product": product}) for product in fetchable]
        assert list(stats["errors"].values()) == [f"HTTPError {status}"] * len(fetchable)  # the type and the status: never the message of the request (T-410)
        assert [(detail["message"], detail["context"]) for detail in stats["errors_detail"]] == [
            (line.format(product=product), {"product": product}) for product in fetchable
        ]  # the record says what the log says
        assert no_waiting == [etl.REQUEST_DELAY_SECONDS] * (len(fetchable) - 1)
        logged = [(record.levelname, record.getMessage()) for record in caplog.records if record.name == etl.logger.name and record.levelname in {"ERROR", "WARNING"}]
        assert logged == [(level, line.format(product=product)) for product in fetchable]

    def test_an_error_that_repeats_an_address_and_a_key_is_kept_by_its_type_and_its_status_alone(self, monkeypatch, caplog, no_waiting):
        """What ``requests`` builds for a failed request: a message that repeats the address that was asked for, with its key. The log, the product records and the run summary keep the type and the status alone (T-410); the run goes on to the last product."""
        address = "https://example.invalid/api/v1/products?key=NOT-A-REAL-KEY"  # made up, and so is its key
        fetchable = [cfg["product"] for cfg in STACK_EOL_PRODUCTS if cfg.get("fetch")]

        def refusing(url, **kwargs):
            raise s.http_error(address, status=503)

        monkeypatch.setattr(requests, "get", refusing)

        with caplog.at_level(logging.ERROR, logger=etl.logger.name):
            products, stats = fetch_stack_eol(now=NOW)

        by_slug = {product["product"]: product for product in products}
        assert [(by_slug[product]["tracked"], by_slug[product]["error"]) for product in fetchable] == [(True, "HTTP 503")] * len(fetchable)
        assert stats["errors"] == dict.fromkeys(fetchable, "HTTPError 503")
        assert [(detail["type"], detail["message"], detail["context"]) for detail in stats["errors_detail"]] == [
            ("HTTPError", f"HTTP 503 fetching {product}: HTTPError 503", {"product": product}) for product in fetchable
        ]
        assert [record.getMessage() for record in caplog.records if record.name == etl.logger.name] == [f"HTTP 503 fetching {product}: HTTPError 503" for product in fetchable]
        assert no_waiting == [etl.REQUEST_DELAY_SECONDS] * (len(fetchable) - 1)  # the pause between two products stays
        for text in (caplog.text, json.dumps(products), json.dumps(stats)):
            assert "example.invalid" not in text and "NOT-A-REAL-KEY" not in text and "Server Error" not in text


class TestSaveStackEol:
    """File persistence, envelope shape and last-good behaviour."""

    OK_STATS = {"products_total": 9, "products_tracked_expected": 3, "products_ok": 2, "errors": {}}

    def _products(self):
        return [
            {"product": "n8n", "label": "n8n", "role": "mi_stack", "tracked": False, "cycles": [], "nearest_eol": None, "days_to_eol": None},
            {
                "product": "debian",
                "label": "Debian",
                "role": "adjacent",
                "tracked": True,
                "cycles": [{"cycle": "13", "release_name": "13 (Trixie)", "latest_release": "13.6", "eol": "2030-06-30", "days_to_eol": 1383}],
                "nearest_eol": "2030-06-30",
                "days_to_eol": 1383,
            },
        ]

    def test_writes_envelope_snapshot_and_summary(self, tmp_path, monkeypatch):
        from src.etl.github import stack_eol_etl as etl

        monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
        assert save_stack_eol(self._products(), self.OK_STATS) is True

        latest = json.loads((tmp_path / "data" / "stack" / "eol_latest.json").read_text(encoding="utf-8"))
        assert latest["source"] == "endoflife.date"
        assert latest["generated_at"]
        assert [p["product"] for p in latest["products"]] == ["n8n", "debian"]
        for product in latest["products"]:
            assert {"product", "label", "cycles", "nearest_eol", "days_to_eol"} <= set(product)

        assert len(list((tmp_path / "data" / "stack").glob("eol_2*.json"))) == 1
        summary = json.loads((tmp_path / "data" / "stack" / "run_summary_latest.json").read_text(encoding="utf-8"))
        assert summary["etl_name"] == "stack_eol"
        assert summary["products_ok"] == 2

    def test_partial_run_keeps_last_good(self, tmp_path, monkeypatch):
        from src.etl.github import stack_eol_etl as etl

        monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
        sentinel = tmp_path / "data" / "stack"
        sentinel.mkdir(parents=True)
        (sentinel / "eol_latest.json").write_text('{"generated_at": "sentinel"}', encoding="utf-8")

        partial = {**self.OK_STATS, "products_ok": 1}  # 1 of 3 < half
        assert save_stack_eol(self._products(), partial) is False
        none_ok = {**self.OK_STATS, "products_ok": 0}
        assert save_stack_eol(self._products(), none_ok) is False
        assert json.loads((sentinel / "eol_latest.json").read_text(encoding="utf-8"))["generated_at"] == "sentinel"


class TestMiStackEolSection:
    """Render smoke for the Tech Radar "Mi stack" EOL card (T-092)."""

    def _write_eol_file(self, tmp_path, products):
        eol_dir = tmp_path / "data" / "stack"
        eol_dir.mkdir(parents=True)
        (eol_dir / "eol_latest.json").write_text(json.dumps({"generated_at": "2026-09-10T00:00:00+00:00", "source": "endoflife.date", "products": products}), encoding="utf-8")

    def test_renders_badges_per_product(self, tmp_path, monkeypatch):
        from src.web.dashboard.components import tech_radar_tab as tab

        monkeypatch.setattr(tab, "get_project_root", lambda: str(tmp_path))
        self._write_eol_file(
            tmp_path,
            [
                {"product": "n8n", "label": "n8n", "tracked": False, "cycles": [], "nearest_eol": None, "days_to_eol": None},
                {"product": "debian", "label": "Debian", "tracked": True, "cycles": [{"cycle": "13", "latest_release": "13.6", "eol": "2030-06-30"}], "nearest_eol": "2030-06-30", "days_to_eol": 1383},
                {"product": "ubuntu", "label": "Ubuntu", "tracked": True, "cycles": [{"cycle": "26.04", "latest_release": "26.04.1", "eol": "2026-10-15"}], "nearest_eol": "2026-10-15", "days_to_eol": 35},
            ],
        )
        rendered = str(tab._render_stack_eol_section())
        assert "n8n" in rendered and "➖" in rendered  # untracked service
        assert "Debian" in rendered and "⚪" in rendered  # fine (>180d)
        assert "Ubuntu" in rendered and "🔴" in rendered  # critical (<90d)
        assert "endoflife.date" in rendered
        assert "13.6" in rendered  # newest cycle's latest release shown

    def test_missing_file_renders_no_section(self, tmp_path, monkeypatch):
        from src.web.dashboard.components import tech_radar_tab as tab

        monkeypatch.setattr(tab, "get_project_root", lambda: str(tmp_path))
        assert tab._render_stack_eol_section() == []

    def test_corrupt_file_renders_no_section(self, tmp_path, monkeypatch):
        from src.web.dashboard.components import tech_radar_tab as tab

        monkeypatch.setattr(tab, "get_project_root", lambda: str(tmp_path))
        eol_dir = tmp_path / "data" / "stack"
        eol_dir.mkdir(parents=True)
        (eol_dir / "eol_latest.json").write_text("{not json", encoding="utf-8")
        assert tab._render_stack_eol_section() == []


def _response(document: Any = None, status: int = 200) -> Mock:
    """A fake ``requests.Response``: ``raise_for_status`` raises on an error status, as the real one does, and a refusal carries no document to read."""
    result: Mock = Mock()
    result.status_code = status
    if status >= 400:
        result.raise_for_status.side_effect = requests.HTTPError(f"{status} Client Error", response=SimpleNamespace(status_code=status))
        result.json.side_effect = ValueError("a refusal carries no document")
    else:
        result.raise_for_status.return_value = None
        result.json.return_value = document
    return result


def _serve(monkeypatch: pytest.MonkeyPatch, documents: dict[str, Any], others: Any) -> list[str]:
    """Make ``requests.get`` answer ``product`` from ``documents`` and every other tracked product with ``others``; returns what was asked, in order."""
    asked: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> Mock:
        asked.append(url.rsplit("/", 1)[1])
        answer = documents.get(asked[-1], others)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(requests, "get", fake_get)
    return asked


def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder``, by relative path and byte for byte."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


SUMMARY_FOLDER = Path("data") / "stack" / "output"  # where the Metrics tab reads the run summaries
# The fields ``BaseETL.run()`` writes to each of its run summaries.
RUN_SUMMARY_FIELDS = {
    "etl_name",
    "start_time",
    "end_time",
    "duration_seconds",
    "records_extracted",
    "records_transformed",
    "records_loaded",
    "records_failed",
    "error_count",
    "errors_detail",
    "checkpoint_status",
    "success",
    "status",
    "empty_streak",
    "last_records_at",
    "output_dir",
}


def _scan(tmp_path: Path) -> tuple:
    """What the Metrics tab's directory scan names under the tmp root: the runs file and every run summary, as (path, mtime, size)."""
    from src.web.dashboard.components.metrics_tab import MetricsManager

    return MetricsManager._scan(tmp_path / "data")


def _metrics(tmp_path: Path) -> tuple[list[dict], list[dict]]:
    """What the Metrics tab builds from the tmp root: one record per source, and its run history."""
    from src.web.dashboard.components.metrics_tab import MetricsManager

    return MetricsManager()._build(_scan(tmp_path), datetime.now(UTC))


def _summary(tmp_path: Path) -> dict:
    return json.loads((tmp_path / SUMMARY_FOLDER / "run_summary_latest.json").read_text(encoding="utf-8"))


def _failed_run_summary(tmp_path: Path, before: dict[str, bytes]) -> dict:
    """Check that a run which read nothing left nothing but its own summary (a dated file and the latest one, one content), and return that summary."""
    tree = _tree(tmp_path)
    folder = SUMMARY_FOLDER.as_posix()
    assert [path for path in tree if path not in before and not path.startswith(f"{folder}/run_summary_")] == []  # no data file, nothing stamped with this run
    dated = [path for path in tree if path not in before and not path.endswith("/run_summary_latest.json")]
    assert len(dated) == 1 and dated[0].startswith(f"{folder}/run_summary_2") and tree[dated[0]] == tree[f"{folder}/run_summary_latest.json"]
    assert all(tree[path] == content for path, content in before.items())  # the previous files as they were
    return json.loads(tree[f"{folder}/run_summary_latest.json"])


def _last_good_files(root: Path) -> None:
    """What a previous run left under ``root``: a snapshot, the latest file and the summary beside them."""
    folder = root / "data" / "stack"
    folder.mkdir(parents=True)
    for name in ("eol_20261101_060000.json", "eol_latest.json"):
        (folder / name).write_text('{"generated_at": "sentinel"}', encoding="utf-8")
    (folder / "run_summary_latest.json").write_text('{"etl_name": "stack_eol"}', encoding="utf-8")


@pytest.fixture
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The retry does not back off, and the pauses between two products are recorded instead of waited."""
    monkeypatch.setattr(etl._fetch_product.retry, "sleep", lambda seconds: None)
    pauses: list[float] = []
    monkeypatch.setattr(etl.time, "sleep", pauses.append)
    return pauses


def _cycle_document(label: str, eol_in_days: int) -> str:
    """A product's document as endoflife.date gives it: one cycle, ending support ``eol_in_days`` days from today (a process runs with the real date)."""
    eol = (date.today() + timedelta(days=eol_in_days)).isoformat()
    return json.dumps({"result": {"label": label, "releases": [{"name": "13", "label": "13", "releaseDate": "2025-08-09", "eolFrom": eol, "latest": {"name": "13.6", "date": "2026-08-05"}}]}})


# The ETL as a process: the real entry point end to end, with ``requests.get`` replaced before a request leaves and every wait taken out. The
# arguments are the root it must write under (checked before anything runs, for the data and for the alert rules), the folder ``src`` is
# imported from, the status every product outside ``answering`` refuses with, ``answering`` (comma-separated) and the documents they answer.
RUNNING_PROCESS = """
import json
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, sys.argv[2])

import src.etl.github.stack_eol_etl as etl
from src.alerts import rules_store
from src.utils.file_system import get_project_root

ROOT = Path(sys.argv[1])
assert get_project_root() == sys.argv[1], "the process would write outside the root it was given"
assert rules_store.default_rules_file() == ROOT / "data" / "alerts" / "rules.json", "the alert rules would be written outside the root"
STATUS, ANSWERING = int(sys.argv[3]), sys.argv[4].split(",")
DOCUMENTS = json.loads(sys.argv[5])


class Answer:
    \"\"\"A response as ``requests`` gives it: ``raise_for_status`` raises on an error status, carrying the response; ``json()`` reads the body.\"\"\"

    def __init__(self, status, body=b""):
        self.status_code, self.content = status, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Error", response=self)

    def json(self):
        return json.loads(self.content)


def answer(url, **kwargs):
    product = url.rsplit("/", 1)[1]
    if product in ANSWERING:
        return Answer(200, DOCUMENTS[product].encode("utf-8"))
    return Answer(STATUS)


requests.get = answer
time.sleep = lambda seconds: None
etl._fetch_product.retry.sleep = lambda seconds: None
etl.main()
"""


def _as_a_process(root: Path, status: int, answering: list[str], documents: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run ``main()`` as a process whose project root and working folder are ``root``: the products in ``answering`` answer their document, every other one refuses with ``status``."""
    environment = {**os.environ, "WATCHTOWER_PROJECT_ROOT": str(root), "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, "-c", RUNNING_PROCESS, str(root), str(REPO_ROOT), str(status), ",".join(answering), json.dumps(documents)],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def _forget_the_log(root: Path) -> None:
    """A run as a process keeps its log under its root when the environment names no other place. It is not a file of the ETL: the tree is checked without it."""
    shutil.rmtree(root / "logs", ignore_errors=True)


class TestTheEndOfTheRun:
    """What ``main()`` ends with, per what the tracked products gave: it used to exit 0 whatever it read."""

    FETCHABLE = [cfg["product"] for cfg in STACK_EOL_PRODUCTS if cfg.get("fetch")]
    ANSWERING = {"debian": PYTHON_V1, "ubuntu": UBUNTU_V1, "python": PYTHON_V1}
    NO_CYCLE = {"result": {"label": "Debian", "releases": []}}
    READ_NOTHING = f"Mi-stack EOL ETL read nothing: 0/{len(FETCHABLE)} tracked products answered with a cycle; nothing was saved and the previous file is kept"
    PAUSES = [etl.REQUEST_DELAY_SECONDS] * (len(FETCHABLE) - 1)  # after each tracked product but the last: an untracked entry pauses nothing

    @pytest.fixture
    def last_good(self, tmp_path, monkeypatch, no_waiting):
        """The files a previous run left under the tmp root, and a run that writes there, does not wait and keeps a record of what the alert sync is given. Returns that record and the pauses between two products."""
        _last_good_files(tmp_path)
        monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
        synced = []
        monkeypatch.setattr(rules_store, "sync_stack_eol_rules", lambda products: synced.append(products) or {"created": 0, "updated": 0, "unchanged": 0, "resolved": 0})
        return synced, no_waiting

    def _latest(self, tmp_path):
        return json.loads((tmp_path / "data" / "stack" / "eol_latest.json").read_text(encoding="utf-8"))

    def test_every_product_refused_fails_the_run_and_keeps_the_previous_files(self, tmp_path, last_good, monkeypatch, caplog):
        synced, pauses = last_good
        before = _tree(tmp_path)
        asked = _serve(monkeypatch, {}, _response(status=403))

        with caplog.at_level("ERROR", logger=etl.logger.name), pytest.raises(RuntimeError) as failed:
            etl.main()

        assert str(failed.value) == self.READ_NOTHING
        said = [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.getMessage().startswith("Mi-stack EOL ETL failed")]
        assert said == [f"Mi-stack EOL ETL failed: RuntimeError: {self.READ_NOTHING}"]  # a local error keeps its message, after its class: what error_text says (T-410)
        assert list(dict.fromkeys(asked)) == self.FETCHABLE  # every tracked product, in order; how many times is the shared retry's policy (Tests/unit/test_retry.py)
        assert pauses == self.PAUSES  # the pause between two tracked products stays
        summary = _failed_run_summary(tmp_path, before)  # no data file written; the run's own summary says how it ended
        assert summary.keys() >= RUN_SUMMARY_FIELDS and summary["etl_name"] == "stack_eol"
        assert (summary["success"], summary["status"], summary["records_loaded"], summary["error_count"]) == (False, "failed", 0, len(self.FETCHABLE))
        assert [(detail["type"], detail.get("context")) for detail in summary["errors_detail"]] == [("HTTPError", {"product": product}) for product in self.FETCHABLE]
        assert synced == []  # a run that read nothing leaves the alert rules alone

    def test_a_network_error_on_every_product_fails_the_run_without_writing(self, tmp_path, last_good, monkeypatch):
        synced, _pauses = last_good
        before = _tree(tmp_path)
        asked = _serve(monkeypatch, {}, requests.ConnectionError("name or service not known"))

        with pytest.raises(RuntimeError) as failed:
            etl.main()

        assert str(failed.value) == self.READ_NOTHING
        assert list(dict.fromkeys(asked)) == self.FETCHABLE  # every tracked product is asked; the attempts per product are the retry's, not this module's
        summary = _failed_run_summary(tmp_path, before)
        assert (summary["success"], summary["status"], summary["error_count"]) == (False, "failed", len(self.FETCHABLE))
        assert [detail["type"] for detail in summary["errors_detail"]] == ["ConnectionError"] * len(self.FETCHABLE)
        assert synced == []

    def test_the_wrapper_says_of_a_request_error_what_error_text_says_and_raises_as_before(self, tmp_path, last_good, monkeypatch, caplog):
        """The wrapper of the script, over an error whose message repeats an address and its key: it says what ``error_text`` says and raises it as before; neither the address nor the key is in the log nor in the run summary (T-410)."""
        _synced, _pauses = last_good
        address = "https://example.invalid/api/v1/products?key=NOT-A-REAL-KEY"  # made up, and so is its key

        def failing():
            raise s.http_error(address, status=503)

        monkeypatch.setattr(etl, "fetch_stack_eol", failing)

        with caplog.at_level(logging.ERROR, logger=etl.logger.name), pytest.raises(requests.HTTPError) as failed:
            etl.main()

        assert failed.value.response.status_code == 503
        assert [record.getMessage() for record in caplog.records if record.name == etl.logger.name] == ["Mi-stack EOL ETL failed: HTTPError 503"]
        summary = _summary(tmp_path)
        assert (summary["success"], summary["status"]) == (False, "failed")
        assert [(detail["type"], detail["message"]) for detail in summary["errors_detail"]] == [("HTTPError", "HTTPError 503")]
        for text in (caplog.text, json.dumps(summary)):
            assert "example.invalid" not in text and "NOT-A-REAL-KEY" not in text and "Server Error" not in text

    def test_a_product_without_a_cycle_on_every_product_fails_the_run(self, tmp_path, last_good, monkeypatch):
        synced, _pauses = last_good
        before = _tree(tmp_path)
        asked = _serve(monkeypatch, {}, _response(self.NO_CYCLE))  # every tracked product answers a well-formed document with no cycle

        with pytest.raises(RuntimeError) as failed:
            etl.main()

        assert str(failed.value) == self.READ_NOTHING
        assert asked == self.FETCHABLE  # a document that answers is not asked again
        summary = _failed_run_summary(tmp_path, before)  # no product failed, and still nothing was read: the run is its own error
        assert (summary["success"], summary["status"], summary["error_count"]) == (False, "failed", 1)
        assert [(detail["type"], detail["message"]) for detail in summary["errors_detail"]] == [("RuntimeError", f"RuntimeError: {self.READ_NOTHING}")]  # the class, then the message: what error_text says (T-410)
        assert synced == []

    def test_every_product_answering_with_a_cycle_saves_the_run_and_syncs_the_alert_rules(self, tmp_path, last_good, monkeypatch):
        synced, pauses = last_good
        asked = _serve(monkeypatch, {product: _response(document) for product, document in self.ANSWERING.items()}, AssertionError("every tracked product has its document"))

        etl.main()

        latest = self._latest(tmp_path)
        assert [p["product"] for p in latest["products"]] == [cfg["product"] for cfg in STACK_EOL_PRODUCTS]
        assert [(p["product"], p["nearest_eol"]) for p in latest["products"] if p["tracked"]] == [("debian", "2029-10-31"), ("ubuntu", "2031-05-29"), ("python", "2029-10-31")]
        assert asked == self.FETCHABLE and pauses == self.PAUSES
        assert len(synced) == 1 and [p["product"] for p in synced[0]] == [cfg["product"] for cfg in STACK_EOL_PRODUCTS]
        summaries = sorted((tmp_path / SUMMARY_FOLDER).glob("run_summary_*.json"))
        assert len(summaries) == 2 and summaries[0].name.startswith("run_summary_2") and summaries[1].name == "run_summary_latest.json"  # a dated file and its twin
        assert summaries[0].read_bytes() == summaries[1].read_bytes()
        summary = _summary(tmp_path)
        assert summary.keys() >= RUN_SUMMARY_FIELDS and (summary["success"], summary["status"], summary["error_count"], summary["records_loaded"]) == (True, "ok", 0, len(STACK_EOL_PRODUCTS))
        records, history = _metrics(tmp_path)
        assert [(event["name"], event["success"]) for event in history] == [("stack_eol", True)]  # once, though the run is left twice
        assert [(record["name"], record["runs_7d"], record["success_count"], record["error_count"]) for record in records] == [("stack_eol", 1, 1, 0)]

    def test_a_failed_run_is_in_the_metrics_history_once_counted_as_failed(self, tmp_path, last_good, monkeypatch):
        """The file beside the data files is not where the tab looks: it never showed that this source had failed."""
        _synced, _pauses = last_good
        _serve(monkeypatch, {}, _response(status=403))

        with pytest.raises(RuntimeError):
            etl.main()

        summary = _summary(tmp_path)
        assert summary.keys() >= RUN_SUMMARY_FIELDS and (summary["success"], summary["status"], summary["error_count"]) == (False, "failed", len(self.FETCHABLE))
        _runs_stamp, scanned = _scan(tmp_path)
        assert [Path(path).parent for path, _mtime, _size in scanned] == [tmp_path / SUMMARY_FOLDER] * 2  # the dated file and its twin, nothing beside the data files
        records, history = _metrics(tmp_path)
        assert [(event["name"], event["success"], event["error_count"]) for event in history] == [("stack_eol", False, len(self.FETCHABLE))]
        assert [(record["name"], record["runs_7d"], record["success_count"], record["error_count"]) for record in records] == [("stack_eol", 1, 0, len(self.FETCHABLE))]

    @pytest.mark.parametrize("others", [_response(status=403), _response(NO_CYCLE)], ids=["others-refused", "others-answer-no-cycle"])
    def test_one_product_answering_with_a_cycle_is_a_partial_run_that_keeps_the_previous_files(self, tmp_path, last_good, monkeypatch, caplog, others):
        synced, _pauses = last_good
        before = _tree(tmp_path)
        asked = _serve(monkeypatch, {"debian": _response(self.ANSWERING["debian"])}, others)

        with caplog.at_level("WARNING", logger=etl.logger.name):
            etl.main()  # ends as it always did: exit 0, and the alert rules are synced from what was read

        assert "Partial run (1/3 products)" in caplog.text
        assert "Mi-stack EOL ETL produced no usable data; previous outputs kept." in caplog.text and "read nothing" not in caplog.text
        assert list(dict.fromkeys(asked)) == self.FETCHABLE and _tree(tmp_path) == before  # nothing written: a partial run leaves no summary either, it neither saved nor failed
        assert len(synced) == 1

    def test_two_products_answering_with_a_cycle_save_the_run(self, tmp_path, last_good, monkeypatch):
        _synced, _pauses = last_good
        answering = {product: _response(document) for product, document in list(self.ANSWERING.items())[:2]}
        _serve(monkeypatch, answering, _response(status=403))

        etl.main()

        adjacent = [p for p in self._latest(tmp_path)["products"] if p["role"] == "adjacent"]
        assert [(p["product"], p["tracked"], p["nearest_eol"]) for p in adjacent] == [("debian", True, "2029-10-31"), ("ubuntu", True, "2031-05-29"), ("python", True, None)]
        summary = _summary(tmp_path)
        assert (summary["success"], summary["status"], summary["records_loaded"], summary["error_count"]) == (
            True,
            "ok",
            len(STACK_EOL_PRODUCTS),
            1,
        )  # saved: a run with errors, not a failed one (only a run that read nothing fails), as the summary beside the data files says
        records, history = _metrics(tmp_path)
        assert [(event["success"], event["error_count"]) for event in history] == [(True, 1)]
        assert [(record["runs_7d"], record["success_count"], record["error_count"]) for record in records] == [(1, 1, 1)]

    def test_a_partial_run_leaves_the_rules_of_the_products_it_could_not_read(self, tmp_path, last_good, monkeypatch):
        """The chain end to end, with the real sync over a rule store under the tmp root: a product that answered decides its rule,
        and one that was refused keeps the rule of its last good run (it used to be resolved, as if back in the clear)."""
        _synced, _pauses = last_good
        rules_file = tmp_path / "alerts" / "rules.json"
        rules_file.parent.mkdir()
        near = [{"product": product, "label": product, "tracked": True, "days_to_eol": 30, "nearest_eol": "2027-01-04"} for product in self.FETCHABLE]
        assert _REAL_SYNC(near, rules_file=rules_file)["created"] == len(self.FETCHABLE)  # what a good run leaves
        monkeypatch.setattr(rules_store, "sync_stack_eol_rules", lambda products: _REAL_SYNC(products, rules_file=rules_file))
        _serve(monkeypatch, {"debian": _response(self.ANSWERING["debian"])}, _response(status=403))  # debian answers with a far date; the other two are refused

        etl.main()

        left = sorted(rule["id"] for rule in rules_store.load_rules(rules_file))
        assert left == sorted(f"stack_eol_{product}" for product in self.FETCHABLE[1:])  # debian's is resolved: it answered

    # --- The alert store is half of what the run owes (T-386): the real sync over a store under the tmp root ---

    CORRUPT_STORE = "{not json"
    UNREADABLE = "The alert-rule store does not hold a list of rules (JSONDecodeError)"

    def test_a_corrupt_alert_store_fails_the_run_and_is_left_as_it_is(self, tmp_path, last_good, monkeypatch, caplog):
        """Every product answers and the store is not a list of rules: the run ends with that error before anything is saved, and the file stays as it was."""
        _synced, _pauses = last_good
        rules_file = tmp_path / "data" / "alerts" / "rules.json"
        rules_file.parent.mkdir(parents=True)
        rules_file.write_text(self.CORRUPT_STORE, encoding="utf-8")
        before = _tree(tmp_path)
        monkeypatch.setattr(rules_store, "sync_stack_eol_rules", _REAL_SYNC)  # the real sync, over the default file under the tmp root
        _serve(monkeypatch, {product: _response(document) for product, document in self.ANSWERING.items()}, AssertionError("every tracked product has its document"))

        with caplog.at_level("ERROR", logger=etl.logger.name), pytest.raises(rules_store.RulesStoreCorrupt) as failed:
            etl.main()

        assert str(failed.value) == self.UNREADABLE
        assert rules_file.read_text(encoding="utf-8") == self.CORRUPT_STORE
        summary = _failed_run_summary(tmp_path, before)  # no data file written: the only new files are the run's own summary, saying that it failed
        assert (summary["success"], summary["status"], summary["records_loaded"]) == (False, "failed", 0)
        assert [(detail["type"], detail["message"]) for detail in summary["errors_detail"]] == [("RulesStoreCorrupt", f"RulesStoreCorrupt: {self.UNREADABLE}")]
        assert "the alert rules were not synced (RulesStoreCorrupt)" in caplog.text
        assert str(tmp_path) not in caplog.text and self.CORRUPT_STORE not in caplog.text  # the type alone: no path, no text of the store
        records, history = _metrics(tmp_path)
        assert [(event["name"], event["success"]) for event in history] == [("stack_eol", False)]  # once, counted as failed

    # --- The same as a process: the exit code the orchestrator reads ---

    @pytest.mark.parametrize("status", [403, 404])
    def test_a_run_as_a_process_that_reads_nothing_exits_1_and_keeps_the_previous_files(self, tmp_path, status):
        """Every tracked product refusing, the script fails (exit 1), leaves every previous file as it was, touches no alert rule, and says how it ended in its own summary."""
        _last_good_files(tmp_path)
        before = _tree(tmp_path)

        done = _as_a_process(tmp_path, status, answering=[], documents={})

        assert done.returncode == 1, done.stderr[-800:]
        assert f"RuntimeError: {self.READ_NOTHING}" in done.stderr
        _forget_the_log(tmp_path)
        summary = _failed_run_summary(tmp_path, before)  # no data file and no alert rule: the only new files are the run's own summary
        assert (summary["success"], summary["status"], summary["records_loaded"], summary["error_count"]) == (False, "failed", 0, len(self.FETCHABLE))
        assert [detail["type"] for detail in summary["errors_detail"]] == ["HTTPError"] * len(self.FETCHABLE)

    @pytest.mark.parametrize("status", [403, 404])
    def test_a_run_as_a_process_that_reads_two_products_exits_0_saves_and_syncs_the_alert_rules(self, tmp_path, status):
        """Two tracked products answer and the third refuses: the script succeeds (exit 0), the latest file holds the run, the alert rules are synced under the root, and the summary counts the refusal."""
        _last_good_files(tmp_path)
        documents = {"debian": _cycle_document("Debian", 10), "ubuntu": _cycle_document("Ubuntu", 2000)}  # python is the one that refuses; debian ends support soon, ubuntu in years

        done = _as_a_process(tmp_path, status, answering=list(documents), documents=documents)

        assert done.returncode == 0, done.stderr[-800:]
        latest = self._latest(tmp_path)
        assert [product["product"] for product in latest["products"]] == [cfg["product"] for cfg in STACK_EOL_PRODUCTS]
        assert [(product["product"], product["tracked"]) for product in latest["products"] if product["role"] == "adjacent"] == [("debian", True), ("ubuntu", True), ("python", status == 403)]
        rules = rules_store.load_rules(tmp_path / "data" / "alerts" / "rules.json")  # the real sync, under the root: a rule for the product near its end, none for the far one or the refused one
        assert [rule["id"] for rule in rules] == ["stack_eol_debian"]
        summary = _summary(tmp_path)
        assert (summary["success"], summary["status"], summary["error_count"]) == (True, "ok", 1)
        assert [(detail["type"], detail.get("context")) for detail in summary["errors_detail"]] == [("HTTPError", {"product": "python"})]

    def test_a_run_as_a_process_that_meets_a_corrupt_alert_store_exits_1_and_keeps_every_previous_file(self, tmp_path):
        """Every product answers and the store is not a list of rules: the script fails (exit 1) before it saves, leaves the previous files and the store byte for byte, and says how it ended in its own summary."""
        _last_good_files(tmp_path)
        store = tmp_path / "data" / "alerts" / "rules.json"
        store.parent.mkdir(parents=True)
        store.write_text(self.CORRUPT_STORE, encoding="utf-8")
        before = _tree(tmp_path)
        documents = {product: _cycle_document(product.capitalize(), 2000) for product in self.FETCHABLE}  # nobody refused: the run's only error is the store's

        done = _as_a_process(tmp_path, 403, answering=list(documents), documents=documents)

        assert done.returncode == 1, done.stderr[-800:]
        assert f"RulesStoreCorrupt: {self.UNREADABLE}" in done.stderr
        _forget_the_log(tmp_path)
        summary = _failed_run_summary(tmp_path, before)  # no data file, no lock, no temporary file: the only new files are the run's own summary
        assert (summary["success"], summary["status"], summary["records_loaded"]) == (False, "failed", 0)
        assert [(detail["type"], detail["message"]) for detail in summary["errors_detail"]] == [("RulesStoreCorrupt", f"RulesStoreCorrupt: {self.UNREADABLE}")]
