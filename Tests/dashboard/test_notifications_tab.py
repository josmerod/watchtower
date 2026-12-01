"""Tests for the notifications tab functionality.

Covers the live ``NotificationsManager`` API over the shared store, the rules
list (managed rules, T-256) and the ``_get_rule_id`` helper. Tests run against a
temporary project root so no real alert state is touched.
"""

from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import dash
import dash_bootstrap_components as dbc
import pytest

from src.alerts import rules_store
from src.services.watcher_events import EventGroup, WatcherEventsSummary
from src.web.dashboard.components import notifications_tab
from src.web.dashboard.components.notifications_tab import (
    NotificationsManager,
    _get_rule_id,
    render_daily_summary_section,
    render_notifications_tab,
    render_rules_list,
)


@pytest.fixture()
def isolated_data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run with the project root inside a temp directory.

    The tab reads the store every producer writes, ``rules_store.default_rules_file()``,
    under the project root the store's module resolves: that is patched here, so the
    tab reads and writes ``<tmp_path>/data/alerts/rules.json`` and never the real one.
    The working directory is sent somewhere else on purpose: it must not matter (T-255).
    """
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setattr(rules_store, "get_project_root", lambda: str(tmp_path))
    return tmp_path


def _open_rules_list_through_the_endpoint() -> Any:
    """Call the callback that fills the rules list the way the browser does when the tab opens."""
    app = dash.Dash("test-notifications", external_stylesheets=[dbc.themes.BOOTSTRAP], suppress_callback_exceptions=True)
    app.layout = dash.html.Div(id="root")
    notifications_tab.register_notifications_callbacks(app)
    body = {
        "output": "rules-list-container.children",
        "outputs": {"id": "rules-list-container", "property": "children"},
        "inputs": [{"id": component, "property": "n_clicks", "value": None} for component in ("reload-rules-btn", "create-rule-btn", "rule-modal-save", "rule-modal-cancel")],
        "changedPropIds": [],
        "state": [],
    }
    response = app.server.test_client().post("/_dash-update-component", json=body)
    assert response.status_code == 200, response.get_data(as_text=True)[-500:]
    return response.get_json()["response"]["rules-list-container"]["children"]


class TestGetRuleId:
    """Tests for the ``_get_rule_id`` helper."""

    def test_get_rule_id_with_object(self) -> None:
        """An object with an ``id`` attribute yields its id."""
        rule = Mock()
        rule.id = "test-id"
        assert _get_rule_id(rule) == "test-id"

    def test_get_rule_id_with_dict(self) -> None:
        """A dict with an ``id`` key yields its id."""
        rule = {"id": "test-id", "name": "Test Rule"}
        assert _get_rule_id(rule) == "test-id"

    def test_get_rule_id_with_string(self) -> None:
        """A bare id value is returned as a string."""
        assert _get_rule_id("test-id") == "test-id"

    def test_get_rule_id_empty(self) -> None:
        """A dict without ``id`` yields an empty string."""
        assert _get_rule_id({"name": "Test Rule"}) == ""

    def test_get_rule_id_object_without_id(self) -> None:
        """An object without an ``id`` attribute falls back to its string form."""
        rule = Mock(spec=[])
        # No `id` attribute -> str(rule)
        assert _get_rule_id(rule) == str(rule)


class TestNotificationsManager:
    """Tests for the live ``NotificationsManager``."""

    def test_rules_file_is_the_store_every_producer_writes(self, isolated_data_root: Path) -> None:
        """The tab reads the file the ETLs write, wherever the process was started from (T-255)."""
        manager = NotificationsManager()

        assert manager.rules_file == rules_store.default_rules_file() == isolated_data_root / "data" / "alerts" / "rules.json"
        assert not (Path.cwd() / "data").exists()  # the cwd is another folder, and nothing was resolved against it

    def test_opening_the_tab_creates_nothing(self, isolated_data_root: Path) -> None:
        """Rendering the tab and filling its rules list create no folder and no file (T-255)."""
        render_notifications_tab()

        _open_rules_list_through_the_endpoint()

        assert sorted(path.name for path in isolated_data_root.iterdir()) == ["elsewhere"]
        assert not NotificationsManager().rules_file.parent.exists()

    def test_saving_a_rule_creates_the_folder_and_the_file(self, isolated_data_root: Path) -> None:
        """The folder and the file appear with the first rule written, not before (T-255)."""
        manager = NotificationsManager()
        assert not manager.rules_file.parent.exists()

        assert manager.save_rule({"id": "rule-1", "name": "A", "active": True}) is True

        assert manager.rules_file == isolated_data_root / "data" / "alerts" / "rules.json"
        assert manager.rules_file.is_file()
        assert [rule["id"] for rule in manager.load_rules()] == ["rule-1"]

    def test_load_rules_empty_when_no_file(self, isolated_data_root: Path) -> None:
        """``load_rules`` returns an empty list when no rules file exists, and creates none."""
        manager = NotificationsManager()
        assert manager.load_rules() == []
        assert not manager.rules_file.parent.exists()

    def test_load_a_store_the_cwd_does_not_see(self, isolated_data_root: Path) -> None:
        """A store written by a producer under the project root is the one the tab shows, cwd or not."""
        rules_store.upsert_rule({"id": "price_x", "name": "Precio: X", "active": True, "auto_managed": True})

        assert [rule["id"] for rule in NotificationsManager().load_rules()] == ["price_x"]

    def test_save_and_load_rule_roundtrip(self, isolated_data_root: Path) -> None:
        """A rule in the store file is read back by the manager.

        The file is written directly, as a producer would, to exercise the read path
        that ``NotificationsManager.load_rules`` relies on.
        """
        import json

        manager = NotificationsManager()
        rule: dict[str, Any] = {
            "id": "rule-1",
            "name": "Test Rule",
            "conditions": [{"condition_type": "keyword_match", "value": "python"}],
            "active": True,
        }
        rules_file = isolated_data_root / "data" / "alerts" / "rules.json"
        rules_file.parent.mkdir(parents=True)
        rules_file.write_text(json.dumps([rule]), encoding="utf-8")

        loaded = manager.load_rules()
        assert len(loaded) == 1
        assert loaded[0]["id"] == "rule-1"
        assert loaded[0]["conditions"][0]["value"] == "python"

    def test_repo_save_rule_roundtrip(self, isolated_data_root: Path) -> None:
        """``NotificationsManager.save_rule`` persists and is readable back.

        Also covers the fresh-store case where the rules file does not exist yet.
        """
        manager = NotificationsManager()
        rule: dict[str, Any] = {"id": "rule-1", "name": "A", "active": True}
        assert manager.save_rule(rule) is True
        assert len(manager.load_rules()) == 1

    def test_repo_save_rule_updates_existing(self, isolated_data_root: Path) -> None:
        """Saving a rule with an existing id replaces it (no duplicates)."""
        manager = NotificationsManager()
        manager.save_rule({"id": "r1", "name": "original", "active": True})
        manager.save_rule({"id": "r1", "name": "updated", "active": False})

        rules = NotificationsManager().load_rules()
        assert len(rules) == 1
        assert rules[0]["name"] == "updated"

    def test_repo_delete_rule(self, isolated_data_root: Path) -> None:
        """``NotificationsManager.delete_rule`` removes a rule by id."""
        manager = NotificationsManager()
        manager.save_rule({"id": "rule-1", "name": "A"})
        assert manager.delete_rule("rule-1") is True
        assert NotificationsManager().load_rules() == []


class TestRenderFunctions:
    """Smoke tests that the render helpers build a layout without raising."""

    def test_render_notifications_tab_returns_container(self) -> None:
        """``render_notifications_tab`` returns a Dash component."""
        layout = render_notifications_tab()
        assert layout is not None

    def test_render_rules_list_empty(self) -> None:
        """``render_rules_list`` handles an empty rule list."""
        layout = render_rules_list([])
        assert layout is not None

    def test_render_rules_list_with_rules(self) -> None:
        """``render_rules_list`` renders one row per rule."""
        rules = [
            {"id": "r1", "name": "First", "active": True},
            {"id": "r2", "name": "Second", "active": False},
        ]
        layout = render_rules_list(rules)
        assert layout is not None


def _iter_text(component: Any) -> Any:
    """Yield every text string in a Dash component tree."""
    if isinstance(component, str):
        yield component
        return
    children = getattr(component, "children", None)
    if children is None:
        return
    if isinstance(children, (list, tuple)):
        for child in children:
            yield from _iter_text(child)
    else:
        yield from _iter_text(children)


class TestRenderSeverityBadge:
    """Watcher-managed rules carry a severity; the rules list surfaces it (T-052)."""

    FRESHNESS_RULE: dict[str, Any] = {
        "id": "data_freshness_t",
        "name": "Freshness: Test",
        "description": "Fuente Test sin datos desde 2026-08-26 18:00 UTC (30h)",
        "severity": "high",
        "active": True,
    }

    def test_high_severity_badge_and_message_render(self) -> None:
        """A high-severity freshness rule shows its badge and message."""
        texts = list(_iter_text(render_rules_list([self.FRESHNESS_RULE])))
        assert "HIGH" in texts
        assert any("Fuente Test sin datos" in t for t in texts)
        assert any("(30h)" in t for t in texts)

    def test_medium_severity_badge(self) -> None:
        """A medium-severity rule renders a MEDIUM badge."""
        rule = {**self.FRESHNESS_RULE, "severity": "medium"}
        assert "MEDIUM" in list(_iter_text(render_rules_list([rule])))

    def test_rules_without_severity_render_without_badge(self) -> None:
        """Plain user rules keep the original rendering (no severity badge)."""
        texts = list(_iter_text(render_rules_list([{"id": "r1", "name": "Plain", "active": True}])))
        assert "HIGH" not in texts
        assert "MEDIUM" not in texts
        assert "Active" in texts


def _iter_buttons(component: Any) -> Any:
    """Yield ``(id, label)`` for every Delete / Disable button in a Dash component tree."""
    comp_id = getattr(component, "id", None)
    if isinstance(comp_id, str) and comp_id.startswith(("delete-rule-", "toggle-rule-")):
        yield comp_id, "".join(_iter_text(component))
    children = getattr(component, "children", None)
    if children is None:
        return
    if isinstance(children, (list, tuple)):
        for child in children:
            yield from _iter_buttons(child)
    else:
        yield from _iter_buttons(children)


def _json_button_ids(node: Any) -> set[str]:
    """Ids of the Buttons in a component tree as the endpoint serialises it."""
    if isinstance(node, dict):
        props = node.get("props", {})
        own = {props["id"]} if node.get("type") == "Button" and isinstance(props.get("id"), str) else set()
        return own | _json_button_ids(props.get("children"))
    if isinstance(node, list):
        return set().union(*(_json_button_ids(child) for child in node)) if node else set()
    return set()


class TestRenderManagedRules:
    """A rule a producer keeps in step each cycle cannot be deleted or disabled from here (T-256).

    ``rules_store.sync_price_rules`` and its siblings recreate every managed rule on each
    cycle, so a Delete or a Disable that worked on them would be undone minutes later. The
    tab hides both buttons on ``auto_managed`` rules and says who manages them.
    """

    @staticmethod
    def _managed(source: str) -> dict[str, Any]:
        rule: dict[str, Any] = {"id": f"{source}_x", "name": "Managed", "active": True, "auto_managed": True, "source": source}
        return rule

    @pytest.mark.parametrize(
        ("source", "mark"),
        [
            ("price_watch", "Gestionada por Precios"),
            ("data_freshness", "Gestionada por el vigilante de frescura"),
            ("stack_cves", "Gestionada por Security"),
            ("stack_eol", "Gestionada por Tech Radar"),
        ],
    )
    def test_managed_rule_hides_both_buttons_and_names_its_manager(self, source: str, mark: str) -> None:
        card = render_rules_list([self._managed(source)])

        texts = list(_iter_text(card))
        assert list(_iter_buttons(card)) == []
        assert mark in texts
        assert "Managed" in texts  # only the buttons go: name, created line and the other badges stay
        assert any(text.startswith("Created") for text in texts)

    def test_managed_rule_of_an_unknown_source_is_still_marked(self) -> None:
        card = render_rules_list([self._managed("a_producer_added_later")])

        assert list(_iter_buttons(card)) == []
        assert "Gestionada automáticamente" in list(_iter_text(card))

    def test_hand_made_rule_keeps_both_buttons_and_carries_no_mark(self) -> None:
        card = render_rules_list([{"id": "rule_1", "name": "Mine", "active": True}])

        assert [button_id for button_id, _ in _iter_buttons(card)] == ["delete-rule-rule_1", "toggle-rule-rule_1"]
        assert "Mine" in list(_iter_text(card))
        assert not any(text.startswith("Gestionada") for text in _iter_text(card))

    def test_rule_flagged_as_not_managed_keeps_both_buttons(self) -> None:
        """Only ``auto_managed`` decides: a rule that says it is not managed keeps its buttons."""
        rule = {"id": "rule_1", "name": "Mine", "active": True, "auto_managed": False, "source": "price_watch"}

        assert len(list(_iter_buttons(render_rules_list([rule])))) == 2

    def test_the_list_the_tab_fills_hides_them_too(self, isolated_data_root: Path) -> None:
        """The rules list the callback builds when the tab opens is the one with the buttons hidden."""
        rules_store.upsert_rule(self._managed("price_watch"))
        rules_store.upsert_rule({"id": "rule_1", "name": "Mine", "active": True})

        listed = _open_rules_list_through_the_endpoint()

        assert _json_button_ids(listed) == {"delete-rule-rule_1", "toggle-rule-rule_1"}


def _daily_summary(groups: list[EventGroup] | None = None) -> WatcherEventsSummary:
    """Build a summary fixture (default: courses x2 + data_freshness x1)."""
    if groups is None:
        groups = [
            EventGroup(
                watcher="courses",
                event_type="new_matching_course",
                count=2,
                latest=datetime(2026, 9, 3, 10, 0, 0),
                latest_relative="hace 2 h",
                message="Nuevo curso que matchea tus keywords: Python avanzado",
            ),
            EventGroup(
                watcher="data_freshness",
                event_type="freshness_stale_to_critical",
                count=1,
                latest=datetime(2026, 9, 3, 9, 0, 0),
                latest_relative="hace 3 h",
                message="Itch.io trending: stale → critical (27 h sin datos)",
            ),
        ]
    per_watcher: dict[str, int] = {}
    for group in groups:
        per_watcher[group.watcher] = per_watcher.get(group.watcher, 0) + group.count
    return WatcherEventsSummary(
        total=sum(group.count for group in groups),
        window_hours=24,
        groups=groups,
        per_watcher=per_watcher,
        generated_at=datetime(2026, 9, 3, 12, 0, 0),
    )


def _iter_ids(component: Any) -> Any:
    """Yield every component id in a Dash component tree."""
    comp_id = getattr(component, "id", None)
    if isinstance(comp_id, str):
        yield comp_id
    children = getattr(component, "children", None)
    if children is None:
        return
    if isinstance(children, (list, tuple)):
        for child in children:
            yield from _iter_ids(child)
    else:
        yield from _iter_ids(children)


class TestDailySummarySection:
    """The 'Últimas 24h' resumen of watcher events (T-083)."""

    def test_zero_events_renders_calm_copy(self) -> None:
        """No events render a calm muted note, not an alarm."""
        texts = list(_iter_text(render_daily_summary_section(_daily_summary(groups=[]))))
        assert any("Sin eventos en las últimas 24h" in t for t in texts)

    def test_headline_counts_events(self) -> None:
        """The headline states the total for the window."""
        joined = "".join(_iter_text(render_daily_summary_section(_daily_summary())))
        assert "3 eventos en las últimas 24h" in joined

    def test_singular_headline(self) -> None:
        """One event reads in singular."""
        group = EventGroup(
            watcher="courses",
            event_type="new_matching_course",
            count=1,
            latest=datetime(2026, 9, 3, 10, 0, 0),
            latest_relative="hace 2 h",
            message="Nuevo curso",
        )
        joined = "".join(_iter_text(render_daily_summary_section(_daily_summary(groups=[group]))))
        assert "1 evento en las últimas 24h" in joined

    def test_group_rows_show_badges_message_and_relative_time(self) -> None:
        """Each group row shows watcher, type, sample message, count and 'hace Xh'."""
        texts = list(_iter_text(render_daily_summary_section(_daily_summary())))
        assert "courses" in texts
        assert "new_matching_course" in texts
        assert any("Nuevo curso que matchea tus keywords" in t for t in texts)
        assert "×2" in texts
        assert "hace 2 h" in texts
        assert "hace 3 h" in texts

    def test_per_watcher_footer(self) -> None:
        """The per-watcher breakdown is surfaced as a footer."""
        texts = list(_iter_text(render_daily_summary_section(_daily_summary())))
        assert any(t.startswith("Por watcher:") for t in texts)
        assert any("courses: 2" in t for t in texts)
        assert any("data_freshness: 1" in t for t in texts)

    def test_tab_layout_keeps_rules_ids_and_adds_summary_ids(self) -> None:
        """The rules section ids stay intact and the summary ids are added."""
        ids = set(_iter_ids(render_notifications_tab()))
        for existing in ("rules-list-container", "rule-save-status", "create-rule-btn", "reload-rules-btn", "rule-modal"):
            assert existing in ids
        for new in ("daily-summary-container", "daily-summary-refresh-btn"):
            assert new in ids
