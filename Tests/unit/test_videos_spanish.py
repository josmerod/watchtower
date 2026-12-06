"""What a visitor of the Videos tab reads is Spanish, and never a raw theme key or a raw channel id (T-138, T-220).

The labels were in English ("Channel:", "Search:", "Date Filter", "Sort:", "Items per page", "Save preset", "Refresh"), so
was the count line ("Showing 48 of 1858 videos") and the card of a record with something missing ("No Title", "views").
The Canal dropdown listed the theme directories under their keys (``aa-dev``), which are directory names, not names; and
nothing kept a raw channel id (``UC…``), which ``channels.json`` may list a channel as, from reaching the screen.

The tests collect every string the layout and a page of it can show (the text of the components, the placeholders, the
options of the dropdowns, the tooltips) and read them as a visitor would. Data frames are hand-built and swapped into the
module-level VideoManager, as in test_videos_theme_filter.py; the one test that goes through the loader reads a file it
wrote under pytest's own temporary directory. No network, nothing under a real ``data/``.
"""

from pathlib import Path
from types import SimpleNamespace

import dash
import pandas as pd
import pytest

from src.etl.goldigging import channel_topics
from src.web.dashboard.components import videos_tab as tab
from src.web.dashboard.utils import DROPDOWN_LABELS

# The theme keys of the fixture, as channels.json would list them, each with a description.
TOPICS = {"aa-dev": "Programming and Development", "zz-python": "Python", "zz-cooking": "Cooking"}
MAIN, DAILY, OTHER_DAILY = "aa-dev", "zz-python", "zz-cooking"
LEGACY, HANDLE = "MatthewBerman", "Fireship"
RAW_ID = "UCmlC4U-_00j40kDagJZwwXQ"  # the raw id YouTube answers for the handle mugiwave: channels.json lists both
CARRIED = "Mugiwave"  # the name YouTube gives that channel, stored with each of its records

# What used to be on screen in English. Case on purpose: "Videos", the title, is Spanish too.
ENGLISH = (
    "Showing",
    "Channel:",
    "All Channels",
    "Search:",
    "Search videos",
    "Date Filter",
    "Sort:",
    "Items per page",
    " items",
    "Save preset",
    "Refresh:",
    "All Time",
    "Last 7",
    "No videos",
    "Prev",
    "Next »",
    "Page ",
    "Unknown channel",
    "No Title",
    "views",
    "Watch later",
    "Hide seen",
    "videos",
)
SPANISH = (
    "Canal:",
    "Tema:",
    "Buscar:",
    "Fecha:",
    "Orden:",
    "Por página:",
    "Preset:",
    "Guardar preset",
    "Actualizar",
    "Todos los canales",
    "Temas principales",
    "Todos los temas",
    "Se muestran",
    "Página 1 de",
    "« Anterior",
    "Siguiente »",
)


def _frame(rows) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    df["published_date"] = pd.to_datetime(df["published_at"], errors="coerce", utc=True)
    return df


def _video(title, channel=HANDLE, days=0, views=1200, ident=None):
    """A record. ``ident`` names the video's URL where titles share their first eleven characters: the feed drops duplicates by URL."""
    return {
        "title": title,
        "url": f"https://www.youtube.com/watch?v={(ident or title)[:11]:<11}".replace(" ", "_"),
        "thumbnail": "",
        "channel": channel,
        "published_at": f"2026-11-{30 - days:02d}",
        "description": "",
        "views": views,
        "length": 120,
    }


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


def _shown(root) -> list[str]:
    """Every string a visitor can read in a component tree: its text, numbers included (the count line's number is a span of its own), placeholders, tooltips and dropdown options."""
    shown = []
    for node in _walk(root):
        if isinstance(node, str):
            shown.append(node)
            continue
        if isinstance(node, (int, float)) and not isinstance(node, bool):
            shown.append(str(node))
            continue
        for prop in ("placeholder", "title", "alt"):
            value = getattr(node, prop, None)
            if isinstance(value, str):
                shown.append(value)
        options = getattr(node, "options", None)
        if isinstance(options, list):
            shown.extend(option["label"] for option in options if isinstance(option, dict) and isinstance(option.get("label"), str))
        labels = getattr(node, "labels", None)
        if isinstance(labels, dict):
            shown.extend(value for value in labels.values() if isinstance(value, str))
    return shown


def _read(root) -> str:
    """The strings of a tree as one text, whitespace-normalized."""
    return " ".join(" ".join(_shown(root)).split())


@pytest.fixture(autouse=True)
def fixture_theme_keys(monkeypatch):
    """Answer every theme lookup from TOPICS instead of the real channels.json."""
    topics = {key: {"description": description, "channels": []} for key, description in TOPICS.items()}
    monkeypatch.setattr(channel_topics, "load_channel_topics", lambda: topics)
    channel_topics._read_topics.cache_clear()
    yield
    channel_topics._read_topics.cache_clear()


@pytest.fixture
def fixture_videos(monkeypatch):
    """Two pages in the main theme, a daily theme, a directory that is no theme, and one named by a raw channel id."""

    def install(with_raw_id: bool = True) -> dict:
        frames = {
            MAIN: _frame([_video(f"dev video {n}", days=n % 28, ident=f"dev{n:08d}") for n in range(60)]),
            DAILY: _frame([_video("py one", channel="SomeChannel")]),
            LEGACY: _frame([_video("mb one", channel="Matthew Berman")]),
        }
        if with_raw_id:
            frames[RAW_ID] = _frame([_video("raw one", channel=CARRIED), _video("raw two", channel=CARRIED), _video("raw three", channel="")])
        monkeypatch.setattr(tab.video_manager, "video_data", frames)
        monkeypatch.setattr(tab.video_manager, "ensure_loaded", lambda force_refresh=False: None)
        return frames

    return install


# ---------------------------------------------------------------------------
# Spanish
# ---------------------------------------------------------------------------


def test_every_label_of_the_tab_is_in_spanish(fixture_videos):
    fixture_videos()

    text = _read(tab.render_videos_tab())

    for spanish in SPANISH:
        assert spanish in text, spanish
    for english in ENGLISH:
        assert english not in text, english


def test_the_count_line_and_the_pager_are_in_spanish(fixture_videos):
    fixture_videos()
    page, pager, _ = tab._video_page("all", "main", None, "all", "date_desc", 48)

    assert "📺 Se muestran 48 de 60 vídeos de los temas principales" in _read(page)
    assert "Página 1 de 2 · 60 vídeos" in _read(pager)
    assert "« Anterior" in _read(pager) and "Siguiente »" in _read(pager)
    for english in ENGLISH:
        assert english not in _read(page) + _read(pager), english


def test_the_lists_the_dropdowns_open_speak_spanish(fixture_videos):
    """The search box of an open list read "Search", Dash's own word. Dash takes the whole set of words or none, so every dropdown gets all seven in Spanish."""
    fixture_videos()

    dropdowns = [node for node in _walk(tab.render_videos_tab()) if isinstance(node, dash.dcc.Dropdown)]

    assert len(dropdowns) == 6
    assert {dropdown.id for dropdown in dropdowns} == {"video-channel-dropdown-new", "videos-theme-dropdown", "video-date-filter-new", "videos-sort-by", "videos-items-per-page-select", "videos-preset-selector"}
    for dropdown in dropdowns:
        assert dropdown.labels == DROPDOWN_LABELS, dropdown.id
    assert set(DROPDOWN_LABELS) == {"select_all", "deselect_all", "selected_count", "search", "clear_search", "clear_selection", "no_options_found"}
    assert DROPDOWN_LABELS["search"] == "Buscar"
    for english in ("Search", "Select All", "Deselect All", "Clear search", "Clear selection", "No options found"):
        assert english not in DROPDOWN_LABELS.values(), english


def test_a_page_no_video_matches_is_announced_in_spanish(fixture_videos):
    fixture_videos()

    page, pager, page_number = tab._video_page("all", DAILY, "nothing matches this", "all", "date_desc", 48)

    assert _read(page) == "No hay vídeos que cumplan estos filtros."
    assert pager is None and page_number == 1


def test_a_page_the_controller_could_not_draw_says_so_in_spanish(fixture_videos, monkeypatch):
    fixture_videos()
    app = dash.Dash("test-videos-spanish")
    tab.register_video_callbacks(app)
    key = next(k for k in app.callback_map if "videos-container.children" in k)
    controller = app.callback_map[key]["callback"].__wrapped__

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(tab, "_video_page", boom)
    monkeypatch.setattr(dash, "callback_context", SimpleNamespace(triggered=[{"prop_id": "video-search-input-new.value", "value": "x"}]))
    page, pager, page_number = controller("all", "main", "x", "all", "date_desc", 48, None, None, 1)

    assert _read(page).startswith("Error al cargar los vídeos: RuntimeError: boom")  # the type before the message (T-410)
    assert pager is None and page_number == 1


def test_a_card_with_something_missing_says_so_in_spanish():
    card = _read(tab.create_video_card({"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "title": None, "published_at": "", "channel": "", "thumbnail": "", "views": 999}))
    assert "Sin título" in card and "Sin fecha" in card and "Canal desconocido" in card and "999 visitas" in card and "Vídeo" in card
    assert "No Title" not in card and "views" not in card and "Unknown" not in card

    no_date = tab.create_video_card({"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "title": "T", "views": 1_500_000})
    assert "1,5M visitas" in _read(no_date)
    assert tab._format_views(1200) == "1K visitas" and tab._format_views(999) == "999 visitas"
    assert tab._format_views(0) is None and tab._format_views("many") is None


def test_a_card_that_cannot_be_built_says_so_in_spanish():
    cards = tab._video_cards([{"url": None, "title": 5}])  # no URL and a title that is not text: nothing to hash

    text = _read(cards)
    assert "No se pudo cargar el vídeo" in text and "Con este registro: 5" in text
    assert "Video Load Error" not in text and "Failed" not in text


def test_the_modal_reads_in_spanish():
    title, body, footer = tab._build_video_modal_content({"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "title": None, "channel": "Chan"})

    assert title == "Sin título"
    assert "Vídeo insertado: Sin título" in str(body)  # the frame's accessible name
    assert "Ver en YouTube" in _read(footer) and "Cerrar" in _read(tab._video_modal_layout())


def test_the_count_of_the_admin_table_is_written_as_spanish_writes_numbers():
    header = tab._channels_admin_section([{"channel": "x", "count": 1234, "last_seen": None, "is_theme": False}])

    assert "1.234" in _read(header) and "1,234" not in _read(header)
    assert "—" in _read(header)  # no date yet


def test_the_toolbar_the_script_builds_is_in_spanish():
    js = (Path(tab.__file__).parents[1] / "assets" / "js" / "video_state.js").read_text(encoding="utf-8")

    assert "▶ Ver más tarde" in js and "👁 Ocultar vistos" in js and "Quitar «" in js
    assert "Mostrando" not in js and "Showing" not in js and "Watch later" not in js


# ---------------------------------------------------------------------------
# A theme reads as what it is about, a raw channel id never shows
# ---------------------------------------------------------------------------


def test_the_canal_dropdown_never_offers_a_bare_theme_key(fixture_videos):
    fixture_videos()
    (dropdown,) = _by_id(tab.render_videos_tab(), "video-channel-dropdown-new")

    labels = {option["value"]: option["label"] for option in dropdown.options}
    assert labels[MAIN] == "Programming and Development (aa-dev)"
    assert labels[DAILY] == "Python (zz-python)"
    for theme in (MAIN, DAILY):  # the two themes with a directory on disk; a theme without one has nothing to offer
        assert labels[theme].startswith(f"{TOPICS[theme]} ("), labels[theme]
    assert labels[LEGACY] == LEGACY  # a channel is listed under its own name
    assert labels["all"] == "Todos los canales"


def test_the_canal_dropdown_offers_a_raw_channel_id_under_the_name_its_videos_carry(fixture_videos):
    fixture_videos()
    (dropdown,) = _by_id(tab.render_videos_tab(), "video-channel-dropdown-new")

    labels = {option["value"]: option["label"] for option in dropdown.options}
    assert RAW_ID in labels, "the channel is not offered at all"  # the value is the directory, which is what the filter needs
    assert labels[RAW_ID] == CARRIED
    assert RAW_ID not in _read(tab.render_videos_tab()), "a raw channel id reached the screen"


@pytest.mark.parametrize(
    "carried,expected",
    [(["Mugiwave", "Mugiwave", "Other"], "Mugiwave"), ([RAW_ID, "  "], "Canal sin nombre"), (["  Mugiwave  "], "Mugiwave"), ([], "Canal sin nombre"), (None, "Canal sin nombre")],
    ids=["most-common", "only-raw-or-blank", "trimmed", "empty", "none"],
)
def test_what_a_raw_channel_id_is_called(carried, expected):
    assert tab._channel_label(RAW_ID, carried) == expected


def test_a_handle_that_only_starts_like_a_channel_id_is_a_name():
    for name in ("UCwe", RAW_ID[:-1], RAW_ID + "x", "ucsomething"):
        assert tab._channel_label(name) == name


def test_a_theme_is_called_what_it_is_about_even_for_the_canal_filter():
    assert tab._channel_label(MAIN) == "Programming and Development (aa-dev)"
    assert tab._channel_label(DAILY, [RAW_ID]) == "Python (zz-python)"  # what its records carry is beside the point


def test_nothing_a_page_shows_under_a_raw_channel_id_is_the_id(fixture_videos):
    fixture_videos()
    page, _, _ = tab._video_page(RAW_ID, "all", None, "all", "date_desc", 48)

    text = _read(page)
    assert "Se muestran 3 de 3 vídeos del canal «Mugiwave»" in text
    assert CARRIED in text and RAW_ID not in text


def test_a_card_under_a_raw_channel_id_names_the_channel(fixture_videos):
    fixture_videos()
    videos = tab.video_manager.get_videos(channel=RAW_ID)

    assert [tab._card_channel(video) for video in videos] == [CARRIED, CARRIED, CARRIED]
    cards = _read(tab._video_cards(videos))
    assert CARRIED in cards and RAW_ID not in cards and "Canal desconocido" not in cards


def test_a_record_that_carries_an_id_instead_of_a_name_shows_no_id():
    assert tab._card_channel({"channel": LEGACY, "channel_name": RAW_ID}) == LEGACY
    assert tab._card_channel({"channel": "", "channel_name": "  "}) == "Canal desconocido"
    assert tab._card_channel({"channel": RAW_ID, "channel_name": None}) == "Canal sin nombre"


def test_the_admin_table_and_a_preset_name_a_raw_channel_id_by_its_name(fixture_videos, monkeypatch):
    fixture_videos()
    text = _read(tab._channels_admin_section(tab.video_manager.get_channel_stats()))
    assert "Mugiwave" in text and RAW_ID not in text and "Programming and Development (aa-dev)" in text
    assert "Canal sin nombre" not in text

    # A preset is named after what the Canal dropdown shows: a raw channel id never reaches the preset dropdown either.
    name = tab._preset_name(tab.video_manager.display_channel(RAW_ID), "all", "all", "date_desc", "")
    assert name == f"{CARRIED} · Siempre · Fecha ⬇"
    assert RAW_ID not in name


def test_the_loader_stores_no_placeholder_and_falls_back_to_no_directory_name(tmp_path, monkeypatch):
    """The loader used to store "No Title" and the directory name for a record without them: both reached the cards, and the directory may be a raw id."""
    (tmp_path / "youtube" / RAW_ID).mkdir(parents=True)
    (tmp_path / "youtube" / RAW_ID / "youtube_videos.json").write_text(
        '[{"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "published_at": "2026-11-20"}, {"url": "https://www.youtube.com/watch?v=jNQXAC9IVRw", "published_at": "2026-11-21", "channel": "Mugiwave"}]',
        encoding="utf-8",
    )
    monkeypatch.setattr(tab, "get_data_path", lambda *parts: tmp_path.joinpath(*parts))
    manager = tab.VideoManager()

    manager.load_data()

    assert manager.display_channel(RAW_ID) == "Mugiwave"
    videos = manager.get_videos(channel=RAW_ID)
    assert [video["title"] for video in videos] == ["", ""]
    cards = _read(tab._video_cards(videos))
    assert "Sin título" in cards and "Mugiwave" in cards and "No Title" not in cards and RAW_ID not in cards
