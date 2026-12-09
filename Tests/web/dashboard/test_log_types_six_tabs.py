"""The error lines of Videos, Valencia Events, Precios, Skills & MCPs, Shortcuts and News name the TYPE of a failed request and never its message (T-410, point 4).

Read as in ``test_log_types_alerts``: every handler is made to fail twice, with a request error and with a local
error, and both sides are read, what the module's logger wrote (``caplog``) and what the handler returned. The
first names the type and holds neither the address nor the key; the second keeps its message.

Six lines printed a traceback (``logger.exception`` and one ``exc_info=True``): the list of Precios, the list and
the notice of Valencia Events, its star, and the controller of Shortcuts. Each keeps its words and carries the
frames of ``error_frames``. Three handlers of Shortcuts catch ``OSError`` (and ``ValueError``) only, and are met
with a failure of that class that carries the request error's message; one of them reads the custom file before it
is written (T-496). A line at WARNING stays at its level.

The callbacks are called the way the browser calls them, POST /_dash-update-component on a bare Dash app through
Flask's test client. Fixtures only: nothing under data/ is read or written (the channel of Videos is written
under the directory of the test, and the custom shortcuts stand behind a file that is not on disk), and the
address of the request error is built from a host that resolves to nothing and a key that was made up for these
tests.
"""

import logging
from pathlib import Path

import pytest

from src.web.dashboard.components import news_tab, price_watch_tab, shortcuts_tab, skills_mcp_tab, saved_items, valencia_events_new_tab as valencia_tab, videos_tab
from Tests.web.dashboard import log_types_support as say


# --- Videos: the preview modal, the load of a channel, a card, the page, the presets ---


PREVIEW_BUTTON = {"type": "wt-video-preview-btn", "index": "abc"}  # a card's play button as the tab draws it
NOT_CLICKED = None  # what the renderer reports for a button nobody clicked

# The answer of the browser to a search, slot by slot in the order of the controller; the pager is an ALL input,
# the list of every page button.
VIDEOS_ASK = [
    say.entry("video-channel-dropdown-new", "value", "all"),
    say.entry("videos-theme-dropdown", "value", "all"),
    say.entry("video-search-input-new", "value", "go"),
    say.entry("video-date-filter-new", "value", "all"),
    say.entry("videos-sort-by", "value", "date_desc"),
    say.entry("videos-items-per-page-select", "value", 25),
    say.entry("videos-refresh-button", "n_clicks", NOT_CLICKED),
    [],
]


def a_channel_whose_file_cannot_be_read(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """One channel under the directory of the test, its file there, and reading it fails."""
    channel = workdir / "youtube" / "a_channel"
    channel.mkdir(parents=True)
    (channel / "youtube_videos.json").write_text("[]", encoding="utf-8")
    monkeypatch.setattr(videos_tab, "get_data_path", lambda *parts: str(workdir.joinpath(*parts)))
    monkeypatch.setattr(videos_tab, "read_text", say.refuse(error))


VIDEOS = [
    say.fired("videos:387", videos_tab, videos_tab.register_video_callbacks, "wt-video-modal.is_open", changed=f"{say.sid(PREVIEW_BUTTON)}.n_clicks", inputs=[[say.entry(PREVIEW_BUTTON, "n_clicks", 1)], say.entry("wt-video-modal-close", "n_clicks", NOT_CLICKED), say.entry("wt-video-modal-x", "n_clicks", NOT_CLICKED)], broken=("_video_registry",), log=True),
    say.direct("videos:469", videos_tab, lambda: videos_tab.VideoManager().load_data(), fail=a_channel_whose_file_cannot_be_read, log=True),
    say.direct("videos:885", videos_tab, lambda: videos_tab._video_cards([{"title": "a video"}]), names=("create_video_card",), log=True, page=True),
    say.fired("videos:1495", videos_tab, videos_tab.register_video_callbacks, "videos-container.children", changed="video-search-input-new.value", inputs=VIDEOS_ASK, through="video-search-input-new", names=("_video_page",), log=True, page=True),
    say.fired("videos:1576", videos_tab, videos_tab.register_video_callbacks, "videos-presets.data", {"videos-preset-save.n_clicks": 1}, through="videos-preset-save", names=("_preset_name",), log=True),
    say.fired("videos:1624", videos_tab, videos_tab.register_video_callbacks, "video-channel-dropdown-new.value", {"videos-preset-selector.value": "evening", "videos-presets.data": {"evening": {"channel": "all"}}}, through="videos-preset-selector", names=("_preset_page_size",), log=True),
]


# --- Valencia Events: the loader, the tab, the list, the notice and the star ---


def a_star_that_cannot_be_looked_up(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    monkeypatch.setattr(saved_items, "lookup_candidate", say.refuse(error))
    monkeypatch.setattr(saved_items, "is_saved", lambda record: False)  # the handler asks the file again after the failure


VALENCIA = [
    say.direct("valencia:114", valencia_tab, valencia_tab.load_valencia_events, broken=("valencia_events_new_repo",), log=True),
    say.direct("valencia:1894", valencia_tab, valencia_tab.render_valencia_events_tab, names=("load_valencia_events",), log=True, page=True),
    say.fired("valencia:2212", valencia_tab, valencia_tab.register_valencia_events_callbacks, f"{valencia_tab.RESULTS_ID}.children", {f"{valencia_tab.SEARCH_ID}.value": "go"}, through=valencia_tab.SEARCH_ID, names=("load_valencia_events",), frames=True, page=True),
    say.fired("valencia:2240", valencia_tab, valencia_tab.register_valencia_events_callbacks, f"{valencia_tab.NOTICE_ID}.children", {f"{valencia_tab.LAST_VISIT_ID}.data": None}, through=valencia_tab.LAST_VISIT_ID, names=("load_valencia_events",), frames=True, page=True),
    # The stars are the garden's: its script writes the click to the store. The answer carries no text of the error.
    say.fired("valencia:2264", valencia_tab, valencia_tab.register_valencia_events_callbacks, f"{valencia_tab.SAVE_OUTCOME_ID}.children", {f"{valencia_tab.SAVE_REQUEST_ID}.data": {"hash": "abc", "n": 3}}, through=valencia_tab.SAVE_REQUEST_ID, fail=a_star_that_cannot_be_looked_up, frames=True),
]


# --- Precios: the list ---


def a_list_whose_snapshot_cannot_be_read(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """The list of products is there, and reading the snapshot fails."""
    monkeypatch.setattr(price_watch_tab, "has_products_list", lambda: True)
    monkeypatch.setattr(price_watch_tab, "load_snapshot", say.refuse(error))


PRICE_WATCH = [
    say.fired("price_watch:495", price_watch_tab, price_watch_tab.register_price_watch_callbacks, f"{price_watch_tab.RESULTS_ID}.children", {f"{price_watch_tab.SEARCH_ID}.value": "go"}, through=price_watch_tab.SEARCH_ID, fail=a_list_whose_snapshot_cannot_be_read, frames=True, page=True),
]


# --- Shortcuts: the custom file read and written, the controller, the catalog ---


def a_custom_file_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    monkeypatch.setattr(shortcuts_tab, "CUSTOM_SHORTCUTS_PATH", say.Unreadable(error))


def a_custom_file_that_cannot_be_written(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    monkeypatch.setattr(shortcuts_tab, "CUSTOM_SHORTCUTS_PATH", say.Unwritable(error))


# The answer of the browser to a search in the catalog, slot by slot in the order of the controller: the cards'
# buttons are an ALL input, the list of every one of them.
SHORTCUTS_ASK = [
    say.entry("search-shortcuts-input", "value", "go"),
    [],
    say.entry("shortcut-modal-close", "n_clicks", NOT_CLICKED),
    say.entry("shortcut-save-btn", "n_clicks", NOT_CLICKED),
    say.entry("shortcut-delete-btn", "n_clicks", NOT_CLICKED),
]

SHORTCUTS = [
    say.direct("shortcuts:80", shortcuts_tab, shortcuts_tab._load_custom_raw, fail=a_custom_file_that_cannot_be_read, as_type=OSError, level=logging.WARNING, log=True),
    say.direct("shortcuts:100", shortcuts_tab, lambda: shortcuts_tab._persist_custom({}), fail=a_custom_file_that_cannot_be_read, as_type=OSError, log=True),
    say.direct("shortcuts:118", shortcuts_tab, lambda: shortcuts_tab._persist_custom({}), fail=a_custom_file_that_cannot_be_written, as_type=OSError, log=True),
    say.fired("shortcuts:488", shortcuts_tab, shortcuts_tab.register_shortcuts_callbacks, "shortcuts-cards-container.children", changed="search-shortcuts-input.value", inputs=SHORTCUTS_ASK, through="search-shortcuts-input", names=("get_shortcuts_data",), frames=True, page=True),
    say.direct("shortcuts:502", shortcuts_tab, shortcuts_tab.get_all_shortcuts, broken=("predefined_shortcuts_repo", "custom_shortcuts_repo"), level=logging.WARNING, log=True),
]


# --- Skills & MCPs: a controller of one subtab ---


SKILLS_SEARCH = skills_mcp_tab._search_id(skills_mcp_tab.SKILLS_MCP_SOURCES[0]["source"])
# A subtab asked for as its first opening asks: its activate store is marked, its page store is empty.
SKILLS_CHANGED, SKILLS_VALUES = f"{SKILLS_SEARCH}-activate.data", {f"{SKILLS_SEARCH}-activate.data": 1}

SKILLS = [
    say.fired("skills:734", skills_mcp_tab, skills_mcp_tab.register_skills_mcp_callbacks, f"{SKILLS_SEARCH}-results.children", SKILLS_VALUES, SKILLS_CHANGED, through=SKILLS_SEARCH, names=("get_rankings",), log=True, page=True),
]


# --- News: Top Tech, a subtab, the global search and the export ---


A_NEWS_TAB = next(tab_def for tab_def in news_tab.NEWS_TAB_DEFINITIONS if news_tab._search_id_for_tab(tab_def) != news_tab.TOP_TECH_SEARCH_ID)
A_NEWS_SEARCH = news_tab._search_id_for_tab(A_NEWS_TAB)
EXPORT_BUTTON = {"type": "news-export", "keys": "a_source"}  # an export button as the tab draws it

NEWS = [
    say.fired("news:669", news_tab, news_tab.register_news_search_callbacks, f"{news_tab.TOP_TECH_SEARCH_ID}-results.children", {f"{news_tab.TOP_TECH_SEARCH_ID}.value": "go"}, through=news_tab.TOP_TECH_SEARCH_ID, names=("get_all_news_data",), log=True, page=True),
    say.fired("news:704", news_tab, news_tab.register_news_search_callbacks, f"{A_NEWS_SEARCH}-results.children", {f"{A_NEWS_SEARCH}.value": "go"}, through=A_NEWS_SEARCH, names=("_render_news_results",), log=True, page=True),
    say.fired("news:775", news_tab, news_tab.register_news_search_callbacks, "news-global-results.children", {"news-global-search-input.value": "go"}, names=("get_all_news_data",), log=True, page=True),
    # The only Input is the export buttons, an ALL one: the request carries the list of every button, the one clicked.
    say.fired("news:792", news_tab, news_tab.register_news_search_callbacks, "news-export-download.data", changed=f"{say.sid(EXPORT_BUTTON)}.n_clicks", inputs=[[say.entry(EXPORT_BUTTON, "n_clicks", 1)]], names=("get_all_news_data",), log=True),
]

CASES = [*VIDEOS, *VALENCIA, *PRICE_WATCH, *SHORTCUTS, *SKILLS, *NEWS]


@pytest.mark.parametrize("kind", say.KINDS)
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_the_line_names_the_type_and_never_the_address(case: say.Case, kind: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    say.check(case, kind, monkeypatch, caplog, capsys, tmp_path)
