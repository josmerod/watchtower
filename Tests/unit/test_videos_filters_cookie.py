"""The filters of the Videos tab stay across reloads: in a cookie the page writes and the layout reads (T-138, T-174).

The theme choice used to go back to the default on every reload, and the page size with it: the script that was meant to
restore the page size looks for a ``<select>`` and the selector is a Dash dropdown. A preference kept in the browser alone can
only reach the page after the request that renders the tab, which then repaints it (a second request, and the default page
seen for a moment). The page writes every change of the six filters into a cookie instead, and the layout reads it when the
tab is rendered, so the tab reopens as it was closed at no extra request (T-211).

Here: what the layout makes of a cookie, which is a visitor's own input and is trusted only as far as the dropdowns agree.
Pure functions over hand-built option lists; nothing under ``data/`` is read or written and no network is touched.
"""

import base64
import json

import pandas as pd
import pytest

from src.etl.goldigging import channel_topics
from src.web.dashboard.components import videos_tab as tab

CHANNEL, THEME, SEARCH, DATE, SORT, PAGE_SIZE = "video-channel-dropdown-new", "videos-theme-dropdown", "video-search-input-new", "video-date-filter-new", "videos-sort-by", "videos-items-per-page-select"
MAIN, DAILY = "aa-dev", "zz-python"
CHANNEL_OPTIONS = [{"label": "Todos los canales", "value": "all"}, {"label": f"Programming and Development ({MAIN})", "value": MAIN}, {"label": "Fireship", "value": "Fireship"}]
THEME_OPTIONS = [{"label": "Temas principales", "value": "main"}, {"label": "Todos los temas", "value": "all"}, {"label": f"Programming and Development ({MAIN})", "value": MAIN}, {"label": f"Python ({DAILY})", "value": DAILY}]
DEFAULTS = {"channel": "all", "theme": "main", "search": "", "date": "all", "sort": "date_desc", "per_page": 48}


def _cookie(**filters) -> str:
    """The cookie as the page writes it: base64 of the JSON object of the filters."""
    return base64.b64encode(json.dumps(filters).encode("utf-8")).decode("ascii")


def _saved(raw: str | None) -> dict:
    return tab._saved_filters(raw, CHANNEL_OPTIONS, THEME_OPTIONS)


def test_the_defaults_are_what_a_first_visit_opens_on():
    assert tab._DEFAULT_FILTERS == DEFAULTS
    assert _saved(None) == DEFAULTS


def test_every_filter_the_dropdowns_offer_comes_back():
    saved = _cookie(channel="Fireship", theme=DAILY, search="kubernetes", date="30", sort="most_viewed", per_page=12)

    assert _saved(saved) == {"channel": "Fireship", "theme": DAILY, "search": "kubernetes", "date": "30", "sort": "most_viewed", "per_page": 12}


def test_a_cookie_written_before_a_filter_existed_leaves_that_filter_on_its_default():
    assert _saved(_cookie(channel="all", theme="all", date="7", sort="date_asc", per_page=96)) == {**DEFAULTS, "theme": "all", "date": "7", "sort": "date_asc", "per_page": 96}


@pytest.mark.parametrize(
    "filters,expected",
    [
        ({"theme": "zz-retired"}, "main"),  # a theme whose directory is gone from the Tema dropdown
        ({"channel": "MatthewBerman"}, "all"),
        ({"date": "14"}, "all"),
        ({"sort": "random"}, "date_desc"),
        ({"per_page": 7}, 48),
        ({"per_page": True}, 48),  # JSON true is an int in Python
        ({"per_page": "12"}, 48),
        ({"per_page": 12.0}, 48),
        ({"theme": ["main"]}, "main"),
        ({"search": ["x"]}, ""),
    ],
    ids=["theme-gone", "channel-gone", "date-not-offered", "sort-not-offered", "page-size-not-offered", "true", "string", "float", "list-theme", "list-search"],
)
def test_a_value_the_dropdowns_do_not_offer_falls_back_to_its_default(filters, expected):
    assert _saved(_cookie(**filters))[next(iter(filters))] == expected


@pytest.mark.parametrize(
    "raw",
    ["", "not base64!", base64.b64encode(b"[]").decode(), base64.b64encode(b"null").decode(), base64.b64encode(b"{broken").decode(), base64.b64encode(b'"a string"').decode(), base64.b64encode(b"\xff\xfe").decode()],
    ids=["empty", "not-base64", "a-list", "json-null", "broken-json", "a-string", "not-text"],
)
def test_a_cookie_that_is_not_what_the_page_writes_opens_on_the_defaults(raw):
    assert _saved(raw) == DEFAULTS


def test_the_search_is_kept_as_written_up_to_a_cap():
    """A cookie is read on every request: one search term cannot grow it without bound."""
    assert _saved(_cookie(search="x" * tab._MAX_SAVED_SEARCH * 2))["search"] == "x" * tab._MAX_SAVED_SEARCH
    assert _saved(_cookie(search="  con espacios y « tiltre » "))["search"] == "  con espacios y « tiltre » "  # the box shows it as it was typed


def test_outside_a_request_there_is_no_cookie_to_read(monkeypatch):
    """A test that renders the tab directly is in no request: the tab opens on the defaults."""
    monkeypatch.setattr(tab, "has_request_context", lambda: False)
    monkeypatch.setattr(tab, "request", None)

    assert tab._opening_filters(CHANNEL_OPTIONS, THEME_OPTIONS) == DEFAULTS


def test_the_cookie_is_read_from_the_request_when_there_is_one(monkeypatch):
    sent = {tab._FILTERS_COOKIE: _cookie(theme=DAILY, per_page=24), "another": "x"}

    class _Request:
        cookies = sent

    monkeypatch.setattr(tab, "has_request_context", lambda: True)
    monkeypatch.setattr(tab, "request", _Request())

    assert tab._opening_filters(CHANNEL_OPTIONS, THEME_OPTIONS) == {**DEFAULTS, "theme": DAILY, "per_page": 24}


@pytest.fixture
def themes(monkeypatch):
    """Answer every theme lookup from the two theme keys the option lists name, instead of the real channels.json."""
    topics = {MAIN: {"description": "Programming and Development", "channels": []}, DAILY: {"description": "Python", "channels": []}}
    monkeypatch.setattr(channel_topics, "load_channel_topics", lambda: topics)
    channel_topics._read_topics.cache_clear()
    yield topics
    channel_topics._read_topics.cache_clear()


def test_the_render_inside_a_request_opens_on_the_cookie(monkeypatch, themes):
    """End to end through the layout: the tab that opens is the tab that was saved."""
    class _Request:
        cookies = {tab._FILTERS_COOKIE: _cookie(theme=DAILY)}

    frames = {directory: _frame([_video(f"{directory} one")]) for directory in (MAIN, DAILY, "Fireship")}
    monkeypatch.setattr(tab, "has_request_context", lambda: True)
    monkeypatch.setattr(tab, "request", _Request())
    monkeypatch.setattr(tab.video_manager, "video_data", frames)
    monkeypatch.setattr(tab.video_manager, "get_channels", lambda: list(frames))
    monkeypatch.setattr(tab.video_manager, "ensure_loaded", lambda force_refresh=False: None)

    layout = tab.render_videos_tab()
    (dropdown,) = _by_id(layout, "videos-theme-dropdown")

    assert dropdown.value == DAILY  # offered by the layout: a theme with a directory on disk
    assert "📺 Se muestra 1 de 1 vídeo del tema «Python (zz-python)»" in _read(layout)


def _frame(rows) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    frame["published_date"] = pd.to_datetime(frame["published_at"], errors="coerce", utc=True)
    return frame


def _video(title: str) -> dict:
    return {"title": title, "url": f"https://www.youtube.com/watch?v={title[:11]:<11}".replace(" ", "_"), "thumbnail": "", "channel": "Channel", "published_at": "2026-11-20", "description": "", "views": 1, "length": 120}


def _walk(node):
    """Yield every node of a Dash component tree; a list of components is walked through."""
    if isinstance(node, (list, tuple)):
        for child in node:
            yield from _walk(child)
        return
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    if not isinstance(children, (list, tuple)):
        children = [children]
    for child in children:
        yield from _walk(child)


def _by_id(layout, wanted_id) -> list:
    return [node for node in _walk(layout) if getattr(node, "id", None) == wanted_id]


def _texts(value) -> list[str]:
    """Every text the tree shows, numbers included (the count line's number is a span of its own)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return [str(value)]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _texts(item)]
    if isinstance(value, dict):
        return _texts(value.get("props", {}).get("children"))
    if hasattr(value, "children"):
        return _texts(value.children)  # a component not yet serialized
    return []


def _read(layout) -> str:
    return " ".join(" ".join(_texts(layout)).split())
