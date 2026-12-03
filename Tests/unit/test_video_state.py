"""Unit tests for the Videos seen/watch-later + preview modal + NUEVO contracts.

Covers T-046 (spec 04 F1: seen/watch-later) and T-065 (spec 04 F3: embed
preview modal; F5: NUEVO badge + counter). Locks the DOM contract that
``assets/js/video_state.js`` depends on: cards carry ``data-video-hash`` and
``data-published-at`` plus the state/preview buttons; the layout exposes the
toolbar slot and the modal the script/callbacks use.
"""

import json
import re
from pathlib import Path
from types import SimpleNamespace

import dash
import pandas as pd
import plotly
import pytest
from dash import html

from src.web.dashboard.components.videos_tab import (
    _build_video_modal_content,
    _extract_youtube_id,
    _video_modal_layout,
    _video_modal_update,
    _video_registry,
    create_video_card,
    register_video_callbacks,
)

_VIDEO = {"url": "https://youtu.be/abc", "title": "Test video", "channel": "Chan", "length": 120, "views": 10}
# Full 11-char YouTube id (the only shape the extraction accepts)
_VIDEO_YT = {"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "title": "Embeddable", "channel": "Chan", "published_at": "2026-08-20"}
_JS_PATH = Path(__file__).resolve().parents[2] / "src" / "web" / "dashboard" / "assets" / "js" / "video_state.js"


def _card_hash(card_repr: str) -> str:
    match = re.search(r"data-video-hash='?\"?([0-9a-f]{32})", card_repr)
    assert match, "card repr missing data-video-hash"
    return match.group(1)


def test_card_carries_video_hash_and_state_buttons():
    card = create_video_card(_VIDEO)
    s = str(card)
    assert "data-video-hash" in s
    assert "wt-video-seen-btn" in s
    assert "wt-video-later-btn" in s


def test_card_hash_is_stable_and_url_derived():
    a = str(create_video_card(_VIDEO))
    b = str(create_video_card({**_VIDEO, "title": "Renamed"}))
    hash_a, hash_b = _card_hash(a), _card_hash(b)
    assert hash_a == hash_b and len(hash_a) == 32  # md5 of the URL


_THUMBNAIL = "https://i.ytimg.com/vi/dQw4w9WgXcQ/mqdefault.jpg"


def _images(node) -> list:
    """Every ``img`` of a component tree."""
    if node is None or isinstance(node, str):
        return []
    if isinstance(node, (list, tuple)):
        return [image for child in node for image in _images(child)]
    own = [node] if isinstance(node, html.Img) else []
    return own + _images(getattr(node, "children", None))


def test_a_card_with_a_thumbnail_loads_it_lazily():
    """The thumbnail asks for its image when it nears the viewport, not as the page lands (T-326).

    A page holds 48 cards and asked YouTube for every thumbnail at each opening; the ones of videos that no
    longer exist answer 404. dash 4.1.0 lists no ``loading`` for ``html.Img``, so the card draws one that does.
    """
    card = create_video_card({**_VIDEO_YT, "thumbnail": _THUMBNAIL, "length": 300})
    (image,) = _images(card)

    assert isinstance(image, html.Img)
    assert image.src == _THUMBNAIL and image.alt == ""  # decorative: the title under it names the video
    assert "card-img-top" in image.className
    assert image.to_plotly_json()["props"]["loading"] == "lazy"
    assert '"loading":"lazy"' in plotly.io.json.to_json_plotly(card)  # the way a callback's answer travels


def test_a_card_without_a_thumbnail_draws_its_placeholder_and_no_image():
    assert _images(create_video_card(_VIDEO_YT)) == []


def _serve_videos_from(monkeypatch, tmp_path, *themes: str):
    """Point the tab at ``<tmp_path>/data/``, holding one dated video per named theme, on a video manager of its own.

    The full layout renders only when the tab has data. These tests used to skip unless the real ``data/youtube/`` was
    there and then depended on its content: a stray, empty folder of a run of the ETL was enough to fail them (T-275).
    """
    from src.web.dashboard.components import videos_tab

    for theme in themes:
        folder = tmp_path / "data" / "youtube" / theme
        folder.mkdir(parents=True)
        (folder / "youtube_videos.json").write_text(json.dumps([{**_VIDEO_YT, "published_at": "2026-08-20T10:00:00Z"}]), encoding="utf-8")
    monkeypatch.setattr(videos_tab, "get_data_path", lambda *parts: str(tmp_path.joinpath("data", *parts)))
    monkeypatch.setattr(videos_tab, "video_manager", videos_tab.VideoManager())


def test_toolbar_slot_in_layout(tmp_path, monkeypatch):
    """The toolbar slot is in the layout when the tab has data (T-046)."""
    from src.web.dashboard.components.videos_tab import render_videos_tab

    _serve_videos_from(monkeypatch, tmp_path, "aa-gen-ai")
    assert "videos-state-toolbar" in str(render_videos_tab())


def test_the_empty_tab_has_neither_toolbar_nor_modal(tmp_path, monkeypatch):
    """Without data the tab says so and renders neither the toolbar nor the modal shell."""
    from src.web.dashboard.components.videos_tab import render_videos_tab

    _serve_videos_from(monkeypatch, tmp_path)
    layout = str(render_videos_tab())
    assert "No hay datos de vídeos" in layout
    assert "videos-state-toolbar" not in layout and "wt-video-modal" not in layout


# ---------------------------------------------------------------------------
# T-065 — spec 04 F3: embed-preview modal
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=30s", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/watch?app=desktop&v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://m.youtube.com/watch?v=dQw4w9WgXcQ&list=PLabc", "dQw4w9WgXcQ"),
        ("https://youtu.be/dQw4w9WgXcQ?t=30", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/shorts/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/embed/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/live/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://vimeo.com/123456789", None),  # not YouTube
        ("https://youtu.be/abc", None),  # too short to be a real id
        ("", None),
        (None, None),
    ],
)
def test_extract_youtube_id_variants(url, expected):
    assert _extract_youtube_id(url) == expected


def test_card_has_preview_button_with_pattern_id():
    """The ▶ overlay carries the pattern id the modal callback matches on."""
    card = str(create_video_card(_VIDEO_YT))
    assert "wt-video-preview-btn" in card
    # pattern id: {"type": ..., "index": <hash>}
    match = re.search(r"type.{0,4}wt-video-preview-btn", card)
    assert match, "preview button id is not pattern-matching on type"
    index_match = re.search(r"index.{0,4}([0-9a-f]{32})", card)
    assert index_match, "preview button id is missing the per-card index"
    assert index_match.group(1) == _card_hash(card)


def test_card_registers_video_for_modal_lookup():
    """The hash the button carries must resolve back to the video record."""
    card_str = str(create_video_card(_VIDEO_YT))
    video = _video_registry.get(_card_hash(card_str))
    assert video is not None
    assert video["title"] == "Embeddable"
    assert video["url"] == _VIDEO_YT["url"]


def test_card_without_youtube_id_omits_preview_button():
    card = str(create_video_card({**_VIDEO_YT, "url": "https://vimeo.com/123456789"}))
    assert "wt-video-preview-btn" not in card


def test_modal_content_contains_nocookie_embed():
    """Modal body embeds via youtube-nocookie for the fixture video (F3)."""
    title, body, footer = _build_video_modal_content(_VIDEO_YT)
    body_str = str(body)
    assert title == "Embeddable"
    assert "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ" in body_str
    assert "fullscreen" in body_str and "allow=" in body_str
    # 16:9 responsive box
    assert "56.25%" in body_str
    footer_str = str(footer)
    # The close button lives in the STATIC modal shell (a string-id callback
    # Input must exist in the initial layout), not in the dynamic footer.
    from src.web.dashboard.components.videos_tab import _video_modal_layout

    assert "wt-video-modal-close" in str(_video_modal_layout())
    assert "https://www.youtube.com/watch?v=dQw4w9WgXcQ" in footer_str


def test_modal_shell_starts_closed_with_slots():
    shell = str(_video_modal_layout())
    for el in ("wt-video-modal", "wt-video-modal-title", "wt-video-modal-body", "wt-video-modal-footer"):
        assert el in shell
    assert "is_open" in shell  # starts closed


def test_the_cross_of_the_header_is_ours_and_speaks_spanish():
    """T-316: dbc's own cross says "Close" and takes no label; the header draws one of the dashboard's, a static Input."""
    from src.web.dashboard.components.videos_tab import _video_modal_layout

    header = _video_modal_layout().children[0]
    assert header.close_button is False  # nothing of dbc's behind ours, or the modal would have two crosses
    cross = header.children[1]
    assert (cross.id, cross.type, cross.className, cross.n_clicks) == ("wt-video-modal-x", "button", "btn-close", 0)
    assert getattr(cross, "aria-label") == "Cerrar"
    assert "Close" not in str(_video_modal_layout())


def test_modal_in_layout_when_data_present(tmp_path, monkeypatch):
    """The modal shell is in the layout when the tab has data (T-065)."""
    from src.web.dashboard.components.videos_tab import render_videos_tab

    _serve_videos_from(monkeypatch, tmp_path, "aa-gen-ai")
    layout = str(render_videos_tab())
    assert "wt-video-modal" in layout
    assert "wt-video-modal-title" in layout
    assert "wt-video-modal-body" in layout
    assert "wt-video-modal-footer" in layout


# ---------------------------------------------------------------------------
# Embed-preview modal controller: only a click may change the modal
#
# The callback's first Input is pattern-matching, so it receives one n_clicks per
# card on screen and cannot tell which one changed: the click that set it running
# is in dash.ctx.triggered. Cards that were only (re)rendered are listed there as
# well, with no click on them yet.
# ---------------------------------------------------------------------------

_PREVIEW_ID = {"type": "wt-video-preview-btn", "index": None}
UNTOUCHED = (dash.no_update, dash.no_update, dash.no_update, dash.no_update)


def _two_cards():
    """Render two cards and return their (hash, video) pairs as the registry knows them."""
    pairs = []
    for video in (_VIDEO_YT, {**_VIDEO_YT, "title": "Second", "url": "https://www.youtube.com/watch?v=jNQXAC9IVRw"}):
        video_hash = _card_hash(str(create_video_card(video)))
        pairs.append((video_hash, video))
    return pairs


def _preview_entry(video_hash, value):
    prop_id = f'{{"index":"{video_hash}","type":"wt-video-preview-btn"}}.n_clicks'
    return {"prop_id": prop_id, "value": value}


def _as_dash(monkeypatch, triggered, triggered_id):
    monkeypatch.setattr(dash, "ctx", SimpleNamespace(triggered=triggered, triggered_id=triggered_id))


def test_click_on_a_card_opens_its_video(monkeypatch):
    (first, _), (second, video) = _two_cards()
    _as_dash(monkeypatch, [_preview_entry(second, 1)], {**_PREVIEW_ID, "index": second})

    is_open, title, body, footer = _video_modal_update()

    assert is_open is True and title == video["title"] == "Second"  # the clicked card, not the first one
    assert "https://www.youtube-nocookie.com/embed/jNQXAC9IVRw" in str(body)
    assert "https://www.youtube.com/watch?v=jNQXAC9IVRw" in str(footer)
    assert first != second


def test_rendered_cards_alone_leave_the_modal_alone(monkeypatch):
    """Every page change re-renders the cards: the callback runs, and must change nothing."""
    (first, _), (second, _) = _two_cards()
    _as_dash(monkeypatch, [_preview_entry(first, None), _preview_entry(second, None)], {**_PREVIEW_ID, "index": first})

    assert _video_modal_update() == UNTOUCHED


def test_close_button_closes_the_modal(monkeypatch):
    _as_dash(monkeypatch, [{"prop_id": "wt-video-modal-close.n_clicks", "value": 1}], "wt-video-modal-close")

    assert _video_modal_update() == (False, *UNTOUCHED[1:])


def test_the_cross_of_the_header_closes_the_modal_too(monkeypatch):
    """T-316: the cross is the modal's second close button, and it alone was clicked."""
    _as_dash(monkeypatch, [{"prop_id": "wt-video-modal-x.n_clicks", "value": 1}], "wt-video-modal-x")

    assert _video_modal_update() == (False, *UNTOUCHED[1:])


def test_click_on_a_card_the_registry_does_not_know_opens_nothing(monkeypatch):
    _as_dash(monkeypatch, [_preview_entry("0" * 32, 1)], {**_PREVIEW_ID, "index": "0" * 32})

    assert _video_modal_update() == UNTOUCHED


def test_controller_survives_a_context_it_cannot_read(monkeypatch):
    _as_dash(monkeypatch, None, None)

    assert _video_modal_update() == UNTOUCHED


def test_modal_callback_reads_the_click_from_the_context_not_from_the_input_list(monkeypatch):
    """The ALL input is a list: comparing it with a number raised, and the modal never opened."""
    app = dash.Dash("test-video-modal")
    register_video_callbacks(app)
    key = next(k for k in app.callback_map if k.startswith("..wt-video-modal.is_open"))
    controller = app.callback_map[key]["callback"].__wrapped__
    (clicked, _), (other, _) = _two_cards()

    # The cards were rendered: the list has no click, and neither has the context
    _as_dash(monkeypatch, [_preview_entry(clicked, None), _preview_entry(other, None)], {**_PREVIEW_ID, "index": clicked})
    assert controller([None, None], None, None) == UNTOUCHED

    # A click on the second card: the list still carries the untouched first one
    _as_dash(monkeypatch, [_preview_entry(other, 1)], {**_PREVIEW_ID, "index": other})
    is_open, title, _, _ = controller([None, 1], None, None)
    assert is_open is True and title == "Second"


def test_modal_callback_wiring():
    app = dash.Dash("test-video-modal-wiring")
    register_video_callbacks(app)

    (entry,) = [e for e in app._callback_list if "wt-video-modal.is_open" in e["output"]]
    assert {"id": '{"index":["ALL"],"type":"wt-video-preview-btn"}', "property": "n_clicks"} in entry["inputs"]  # every card's ▶
    assert {"id": "wt-video-modal-close", "property": "n_clicks"} in entry["inputs"]
    assert {"id": "wt-video-modal-x", "property": "n_clicks"} in entry["inputs"]  # the cross of the header (T-316)
    assert len(entry["inputs"]) == 3
    assert entry["prevent_initial_call"] is True
    for slot in ("wt-video-modal.is_open", "wt-video-modal-title.children", "wt-video-modal-body.children", "wt-video-modal-footer.children"):
        assert slot in entry["output"]


# ---------------------------------------------------------------------------
# T-065 — spec 04 F5: NUEVO badge + counter
# ---------------------------------------------------------------------------


def test_card_carries_published_date_attribute():
    """Parsed published_date wins; raw published_at is the fallback."""
    dated = str(create_video_card({**_VIDEO_YT, "published_date": pd.Timestamp("2026-08-20T10:00:00+00:00")}))
    assert "data-published-at" in dated
    assert "2026-08-20T10:00:00+00:00" in dated

    raw_only = str(create_video_card(_VIDEO_YT))
    assert "data-published-at" in raw_only
    assert "2026-08-20" in raw_only


def test_card_without_publish_date_has_empty_attribute():
    undated = str(create_video_card({"url": _VIDEO_YT["url"], "title": "No date"}))
    # Attribute always present; empty value is falsy so the JS skips it.
    assert "data-published-at=''" in undated or 'data-published-at=""' in undated


def test_js_contract_for_nuevo_badges():
    """Lock the hook points video_state.js must keep for F5."""
    js = _JS_PATH.read_text(encoding="utf-8")
    assert "wt_videos_last_visit" in js, "localStorage last-visit key renamed"
    assert "data-published-at" in js, "published-date attribute no longer read"
    assert "wt-video-new-badge" in js, "badge class renamed"
    assert "NUEVO" in js, "badge label changed"
    assert "wt-video-counts" in js, "toolbar counter target changed"
    # House rules: observer debounced, last-visit bump debounced
    assert "MutationObserver" in js and "scheduleRefresh" in js
    assert js.count("setTimeout") >= 2, "debounces removed (observer + last-visit stamp)"


# ---------------------------------------------------------------------------
# T-220 — the page says what the visitor sees once the script hides cards
#
# The seen / watch-later filters live in the browser: the server counts the
# page it drew, the script hides cards from it. Here: what the server writes
# for the script to rewrite, and where both live in the layout.
# ---------------------------------------------------------------------------

_CSS_PATH = _JS_PATH.parents[1] / "css" / "videos.css"


def _js() -> str:
    return _JS_PATH.read_text(encoding="utf-8")


def _walk(node):
    """Yield every node of a Dash component tree."""
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    if not isinstance(children, (list, tuple)):
        children = [children]
    for child in children:
        yield from _walk(child)


def _flat(root) -> str:
    """Every string and number the tree shows, in order, run together with single spaces (the count line's number is a span of its own)."""
    pieces = (node for node in _walk(root) if isinstance(node, (str, int)) and not isinstance(node, bool))
    return " ".join(str(piece).strip() for piece in pieces if str(piece).strip())


def _by_id(root, wanted_id) -> list:
    return [node for node in _walk(root) if getattr(node, "id", None) == wanted_id]


def test_the_count_line_counts_the_page_and_names_what_the_filters_select():
    from src.web.dashboard.components.videos_tab import _count_line

    line = _count_line(48, 1858, "de los temas principales", None, "all")

    assert _flat(line) == "📺 Se muestran 48 de 1858 vídeos de los temas principales"
    assert [node.children for node in _by_id(line, "wt-video-shown")] == [48]
    assert [node.children for node in _by_id(line, "wt-video-shown-verb")] == ["📺 Se muestran"]
    assert line.id == "videos-count-line"
    assert "Showing" not in _flat(line), "the count line is not in Spanish"


def test_the_count_line_agrees_in_number_with_what_it_shows():
    """One video shown reads "Se muestra 1": the verb is the script's to rewrite too."""
    from src.web.dashboard.components.videos_tab import _count_line

    assert _flat(_count_line(1, 3, "de todos los temas", None, "all")) == "📺 Se muestra 1 de 3 vídeos de todos los temas"
    assert _flat(_count_line(1, 1, "de todos los temas", None, "all")) == "📺 Se muestra 1 de 1 vídeo de todos los temas"


def test_the_count_line_says_what_the_search_and_the_date_leave_out():
    from src.web.dashboard.components.videos_tab import _count_line

    both = _flat(_count_line(5, 5, "de todos los temas", "kubernetes", "30"))
    assert both == "📺 Se muestran 5 de 5 vídeos de todos los temas (que contienen «kubernetes», de los últimos 30 días)"
    assert _flat(_count_line(5, 5, "de todos los temas", "kubernetes", "all")) == "📺 Se muestran 5 de 5 vídeos de todos los temas (que contienen «kubernetes»)"
    assert _flat(_count_line(5, 5, "de todos los temas", None, "7")) == "📺 Se muestran 5 de 5 vídeos de todos los temas (de los últimos 7 días)"
    assert _flat(_count_line(5, 5, "de todos los temas", "", "all")) == "📺 Se muestran 5 de 5 vídeos de todos los temas"


@pytest.fixture
def fixture_videos(monkeypatch):
    """One main-theme directory (``aa-dev``, a key of channels.json) with one video, so the tab renders its full layout; the loader is frozen."""
    from src.web.dashboard.components import videos_tab

    frame = pd.DataFrame([{"title": "Only", "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "thumbnail": "", "channel": "Chan", "published_at": "2026-11-20", "description": "", "views": 1, "length": 120}])
    frame["published_date"] = pd.to_datetime(frame["published_at"], errors="coerce", utc=True)
    monkeypatch.setattr(videos_tab.video_manager, "video_data", {"aa-dev": frame})  # the tab opens on the main themes: any other directory would show nothing
    monkeypatch.setattr(videos_tab.video_manager, "ensure_loaded", lambda force_refresh=False: None)
    return videos_tab.render_videos_tab()


def test_the_toolbar_lives_outside_what_the_server_repaints(fixture_videos):
    """The empty-page notice goes in the toolbar slot. Inside the container, every new page of cards would wipe it."""
    (toolbar,) = _by_id(fixture_videos, "videos-state-toolbar")
    (container,) = _by_id(fixture_videos, "videos-container")
    (line,) = _by_id(fixture_videos, "videos-count-line")

    assert toolbar is not None and container is not None and line is not None
    assert toolbar not in list(_walk(container)), "the toolbar is inside the container the controller repaints"
    assert list(_walk(container))[1] is line, "the count line is not the first thing the container shows"
    assert "videos-state-toolbar" in _js(), "the script no longer fills the toolbar slot"


def test_the_script_rewrites_the_count_and_explains_an_empty_page():
    """A page whose 48 cards the filters hid still read "Showing 48 of 1858 videos" (T-220)."""
    js = _js()

    assert 'document.getElementById("wt-video-shown")' in js and 'document.getElementById("wt-video-shown-verb")' in js, "the script no longer rewrites the count"
    assert "wt-video-hidden-note" in js, "the count line no longer says how many cards are hidden and by what"
    assert 'id="wt-video-empty-notice"' in js and "wt-video-empty-notice" in js, "no notice for a page left empty"
    assert "Quitar «" in js, "the notice offers no way to lift the filters"
    assert "están ocultos" in js and "está oculto" in js, "the notice does not say why the page is empty"
    assert "wt-video-filter-btn" in js and "wt-video-hide-seen-btn" in js, "the toggles changed id"


def test_the_script_names_the_filters_in_spanish_and_says_what_they_do():
    """With the seen filter on, its button read "Mostrando vistos (N)": it hides them (T-220)."""
    js = _js()

    assert "Ocultando vistos" in js and "Ocultar vistos" in js and "Solo ver más tarde" in js and "Ver más tarde" in js
    for english in ("Mostrando vistos", "Showing", "Watch later", "Hide seen", "Showing seen"):
        assert english not in js, english


def test_the_script_counts_the_new_cards_it_left_visible():
    """A card the filters hide is not a new video the visitor can see."""
    js = _js()

    badge_loop = js[js.index("function applyNewBadges()") : js.index("/* ---- Seen / watch-later state")]
    assert badge_loop.index("if (!isShown(card)) return;") < badge_loop.index("fresh++;"), "hidden cards are counted as new"
    assert "wt-video-has-new" in js and "counts.style" not in js, "the count is coloured by an inline style the sheets outrank"


def test_the_script_judges_each_card_again_on_every_pass():
    """Dash reuses a card's element for the video that takes its place when the page changes: a verdict kept on the element badged the newcomer with the video it replaced (12 NUEVO over 5 new ones, after a search)."""
    js = _js()
    badge_loop = js[js.index("function applyNewBadges()") : js.index("/* ---- Seen / watch-later state")]

    assert "dataset.wtNew" not in js, "a card is badged by a verdict kept on its element"
    assert "isNewCard(card)" in badge_loop and "pill.remove()" in badge_loop, "a badge is neither judged again nor taken off a card that is no longer new"


def test_the_count_line_separates_its_parts_with_spaces():
    """The verb and the number are spans: without spaces of their own between them the line reads "Se muestran48de 150" as text, copied or read aloud."""
    from src.web.dashboard.components.videos_tab import _count_line

    line = _count_line(48, 1858, "de los temas principales", None, "all")

    assert [node if isinstance(node, str) else node.id for node in line.children] == ["wt-video-shown-verb", " ", "wt-video-shown", " ", "de 1858 vídeos de los temas principales"]


def test_the_hidden_count_is_set_off_by_a_space_not_only_by_a_margin():
    """What the script appends to the count line reads the same as text as it does on screen."""
    js = _js()

    assert 'setText(note, " (" + hidden' in js
    assert 'note.className = "mx-1"' not in js


def test_the_script_hides_the_grid_cell_of_a_filtered_card():
    """The card sits in the column Dash draws around it. Hidden alone it left an empty slot where it stood: three seen videos tore three holes in the page."""
    js = _js()

    assert "cellOf(card).style.display = show" in js and 'return cellOf(card).style.display !== "none";' in js
    assert "card.style.display = show" not in js, "the card is hidden inside a cell that stays"


def test_the_script_keeps_the_marks_the_stylesheet_fills():
    """The toggle that is on is marked by a class and a state, which `videos.css` fills: inline styles lose to the sheets."""
    js = _js()
    css = _CSS_PATH.read_text(encoding="utf-8")

    assert 'classList.toggle("wt-video-active", on)' in js
    assert 'setAttribute("aria-pressed", on ? "true" : "false")' in js
    assert "wt-video-active" in css and 'aria-pressed="true"' in css
    assert "!important" in css, "the fill of the active toggle is not !important: the blanket rules of the other sheets win"
