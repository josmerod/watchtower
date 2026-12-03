"""Unit tests for the 🆕 Novedades changelog modal (T-089) and its notice of a new version (T-238).

Covers three layers:
- the repo-root ``changelog.json`` (parses, schema, newest-first ordering),
- the component renderer (elements built, hidden data div carries the version,
  modal starts closed, missing/invalid file renders nothing, the notice is hidden
  next to the 🆕 button), and
- callback registration (single guarded callback, prevent_initial_call).
"""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import dash

from src.web.dashboard.components.changelog_modal import (
    _next_modal_state,
    load_changelog,
    register_changelog_callbacks,
    render_changelog_elements,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CHANGELOG_FILE = REPO_ROOT / "changelog.json"


def _iter_components(component):
    """Yield component and every descendant that looks like a Dash component."""
    yield component
    children = getattr(component, "children", None)
    if children is None:
        return
    kids = children if isinstance(children, (list, tuple)) else [children]
    for kid in kids:
        if hasattr(kid, "id") or hasattr(kid, "children"):
            yield from _iter_components(kid)


def _find_by_id(elements, target_id):
    """Return the first component (any depth) whose id equals target_id."""
    for element in elements:
        for component in _iter_components(element):
            if getattr(component, "id", None) == target_id:
                return component
    return None


class TestChangelogFile:
    """The versioned changelog.json at the repo root."""

    def test_parses_and_has_schema_fields(self):
        data = json.loads(CHANGELOG_FILE.read_text(encoding="utf-8"))

        assert isinstance(data["version"], str) and data["version"]
        assert isinstance(data["generated_at"], str) and data["generated_at"]
        entries = data["entries"]
        assert isinstance(entries, list) and 1 <= len(entries) <= 4
        for entry in entries:
            assert {"date", "title", "items"} <= set(entry)
            assert isinstance(entry["date"], str) and entry["date"]
            assert isinstance(entry["title"], str) and entry["title"]
            assert isinstance(entry["items"], list) and entry["items"]
            assert all(isinstance(item, str) and item for item in entry["items"])

    def test_entries_sorted_newest_first(self):
        data = json.loads(CHANGELOG_FILE.read_text(encoding="utf-8"))
        dates = [entry["date"] for entry in data["entries"]]
        assert dates == sorted(dates, reverse=True)

    def test_load_changelog_default_path(self):
        data = load_changelog()
        assert data is not None
        assert data["version"]


class TestRenderChangelogElements:
    """The self-contained layout builder."""

    def test_renders_data_div_button_and_modal(self):
        elements = render_changelog_elements()
        assert elements, "valid changelog must render elements"

        ids = {getattr(c, "id", None) for e in elements for c in _iter_components(e)}
        assert "changelog-data" in ids
        assert "changelog-open-button" in ids
        assert "changelog-new-dot" in ids
        assert "changelog-modal" in ids
        assert "changelog-modal-close" in ids
        assert "changelog-modal-x" in ids
        assert "changelog-reload-button" in ids

    def test_the_cross_of_the_header_is_ours_and_speaks_spanish(self):
        """T-316: dbc's own cross says "Close" in English and takes no label; the header draws one of the dashboard's."""
        elements = render_changelog_elements()
        modal = _find_by_id(elements, "changelog-modal")
        header = modal.children[0]
        assert header.close_button is False  # nothing of dbc's behind ours, or the modal would have two crosses
        cross = _find_by_id(elements, "changelog-modal-x")
        assert cross is not None and header.children[1] is cross
        assert getattr(cross, "aria-label") == "Cerrar"
        assert cross.type == "button" and cross.className == "btn-close"
        assert cross.n_clicks == 0  # an Input with a count from the first render
        assert "Close" not in str(cross)

    def test_hidden_data_div_carries_version(self):
        elements = render_changelog_elements()
        holder = _find_by_id(elements, "changelog-data")
        assert holder is not None
        assert holder.style.get("display") == "none"
        payload = json.loads(holder.children)
        assert payload["version"] == load_changelog()["version"]

    def test_modal_starts_closed_with_static_content(self):
        elements = render_changelog_elements()
        modal = _find_by_id(elements, "changelog-modal")
        assert modal is not None
        assert modal.is_open is False
        # Body is built server-side at layout time, not via callback outputs.
        assert modal.children is not None and len(modal.children) > 0

    def test_missing_file_renders_nothing(self, tmp_path):
        missing = tmp_path / "does_not_exist.json"
        assert load_changelog(path=missing) is None
        assert render_changelog_elements(path=missing) == []

    def test_invalid_json_renders_nothing(self, tmp_path):
        broken = tmp_path / "broken.json"
        broken.write_text("{not valid json", encoding="utf-8")
        assert load_changelog(path=broken) is None
        assert render_changelog_elements(path=broken) == []

    def test_schema_without_version_renders_nothing(self, tmp_path):
        incomplete = tmp_path / "incomplete.json"
        incomplete.write_text(json.dumps({"entries": []}), encoding="utf-8")
        assert load_changelog(path=incomplete) is None
        assert render_changelog_elements(path=incomplete) == []


class TestNewVersionNotice:
    """The notice «Hay una versión nueva · Recargar» (T-238): a fourth element, hidden, next to the 🆕 button.

    ``assets/js/changelog_state.js`` shows it when the page in front is of another build than the server, and reloads on a click. The
    element is only rendered — nothing here decides when: a page is never reloaded from a callback.
    """

    def _notice(self, elements):
        notice = _find_by_id(elements, "changelog-reload-button")
        assert notice is not None, "the notice must be rendered with the rest of the header"
        return notice

    def test_it_sits_right_after_the_novedades_button(self):
        elements = render_changelog_elements()
        positions = [getattr(e, "id", None) for e in elements]
        assert positions == ["changelog-data", "changelog-open-button", "changelog-reload-button", "changelog-modal"]

    def test_it_is_hidden_until_the_script_shows_it(self):
        assert self._notice(render_changelog_elements()).style.get("display") == "none"

    def test_it_wears_the_classes_the_header_already_has(self):
        assert self._notice(render_changelog_elements()).className.split() == ["btn", "btn-sm", "btn-outline-light"]

    def test_it_says_what_it_does_in_spanish(self):
        notice = self._notice(render_changelog_elements())
        assert [part if isinstance(part, str) else part.children for part in notice.children] == ["Hay una versión nueva · ", "Recargar"]
        assert notice.title == "Recarga la página para verla"

    def test_no_callback_can_fire_it(self):
        """The reload is the script's: the button carries no ``n_clicks``, so nothing registers it as an Input."""
        assert "n_clicks" not in self._notice(render_changelog_elements())

    def test_without_a_changelog_there_is_no_notice_either(self, tmp_path):
        assert render_changelog_elements(path=tmp_path / "missing.json") == []


class TestRegisterCallbacks:
    """Callback registration follows the repo's anti-self-open pattern."""

    def test_registers_single_guarded_callback(self):
        app = Mock()
        register_changelog_callbacks(app)

        app.callback.assert_called_once()
        kwargs = app.callback.call_args.kwargs
        assert kwargs["prevent_initial_call"] is True
        # Three Inputs: the 🆕 open button and the two close buttons — the notice is not one of them.
        inputs = kwargs["inputs"] if "inputs" in kwargs else list(app.callback.call_args.args[1:])
        assert len(inputs) == 3
        wired = [getattr(entry, "component_id", None) for entry in inputs]
        assert wired == ["changelog-open-button", "changelog-modal-close", "changelog-modal-x"]


class TestToggleLogic:
    """The open/close decision function behind the callback."""

    def test_open_button_click_opens(self):
        assert _next_modal_state("changelog-open-button", 1, 0) is True

    def test_close_button_click_closes(self):
        assert _next_modal_state("changelog-modal-close", 3, 1) is False

    def test_the_cross_of_the_header_closes_too(self):
        """T-316: the cross is a second close button; its own count is the one read."""
        assert _next_modal_state("changelog-modal-x", 3, 1) is False
        assert _next_modal_state("changelog-modal-x", 3, None) is dash.no_update

    def test_the_callback_hands_each_button_its_own_count(self, monkeypatch):
        """The callback reads the count of the button that fired: the footer's or the cross's, never the other one's."""
        app = dash.Dash("test-changelog-modal")
        register_changelog_callbacks(app)
        key = next(k for k in app.callback_map if k.startswith("changelog-modal.is_open"))
        controller = app.callback_map[key]["callback"].__wrapped__
        ctx = SimpleNamespace(triggered_id="changelog-modal-x")
        monkeypatch.setattr(dash, "ctx", ctx)
        assert controller(3, None, 1) is False  # the cross was clicked, the footer was not
        assert controller(3, 1, None) is dash.no_update
        ctx.triggered_id = "changelog-modal-close"
        assert controller(3, 1, None) is False
        assert controller(3, None, 1) is dash.no_update

    def test_zero_clicks_is_noop(self):
        # Component-added firings carry n_clicks=0/None — must never open.
        assert _next_modal_state("changelog-open-button", 0, 0) is dash.no_update
        assert _next_modal_state("changelog-open-button", None, None) is dash.no_update

    def test_unknown_trigger_is_noop(self):
        assert _next_modal_state(None, 5, 5) is dash.no_update
        assert _next_modal_state("something-else", 5, 0) is dash.no_update


if __name__ == "__main__":
    raise SystemExit(__import__("pytest").main([__file__, "-v"]))
