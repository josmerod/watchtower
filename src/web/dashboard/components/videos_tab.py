import base64
import hashlib
import json
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import dash
import dash_bootstrap_components as dbc
import pandas as pd
from dash import ALL, Input, Output, State, dcc, html
from flask import has_request_context, request

from src.etl.goldigging import channel_topics
from src.etl.goldigging.theme_groups import GROUPS, entry_script
from src.exceptions.base import error_text
from src.utils.logging import get_logger
from src.web.dashboard.components.items_per_page_selector import register_items_per_page_callback
from src.web.dashboard.components.shared.cache import read_text
from src.web.dashboard.components.shared.icons import icon
from src.web.dashboard.components.shared.table import paginate
from src.web.dashboard.utils import DROPDOWN_LABELS, get_data_path

# Configure logging
logger = get_logger(__name__)


def _canonical_channel(name: str) -> str:
    """Normalize a channel directory name for de-duplication.

    Channel directories can appear under variant names for the same channel
    (e.g. ``MatthewBerman`` vs ``matthew-berman`` vs ``MatthewBerman-videos``).
    This folds common variants so the dropdown and the "all" feed don't list
    the same channel twice.

    Args:
        name: Raw channel directory name.

    Returns:
        A canonical, comparable key (lowercased, trimmed of common suffixes
        and separators).
    """
    canonical = name.strip().lower()
    for suffix in ("-videos", "_videos", "-channel", "_channel", "-official", "_official"):
        if canonical.endswith(suffix):
            canonical = canonical[: -len(suffix)]
    return canonical.replace("_", "-").strip("-")


# Theme buckets are the directories goldigging_youtube_posts.py writes, one
# per key of src/etl/goldigging/channels.json (T-074 counts them in the 📡
# Canales admin view; T-088 filters by them in the 📺 Videos tab). The helper
# next to that file holds the definition and the ETL uses the same one. The
# prefix test it replaces knew only ``aa-`` and ``zz-``, so the ``z-`` themes
# never reached the Tema dropdown (T-138).
#
# The Tema dropdown opens on the main themes (T-138, T-174): the keys under ``aa-``, which the ETL fetches on every run
# and which hold most of the channels. Every other theme keeps its own option; ``all`` is the whole feed.
_THEME_MAIN_VALUE = "main"
_THEME_MAIN_LABEL = "Temas principales"
_THEME_ALL_VALUE = "all"
_THEME_ALL_LABEL = "Todos los temas"
_THEME_DEFAULT_VALUE = _THEME_MAIN_VALUE
_CHANNEL_ALL_VALUE = "all"
_CHANNEL_ALL_LABEL = "Todos los canales"
_DEFAULT_PAGE_SIZE = 48  # what the page-size selector starts on, and what the controller reads when it holds nothing
_DATE_OPTIONS = [
    {"label": "Siempre", "value": "all"},
    {"label": "Últimos 7 días", "value": "7"},
    {"label": "Últimos 30 días", "value": "30"},
    {"label": "Últimos 90 días", "value": "90"},
]
_SORT_OPTIONS = [
    {"label": "Fecha ⬇", "value": "date_desc"},
    {"label": "Fecha ⬆", "value": "date_asc"},
    {"label": "Más vistos", "value": "most_viewed"},
]
_PER_PAGE_OPTIONS = [{"label": str(size), "value": size} for size in (12, 24, 48, 96)]
SEARCH_DEBOUNCE_MS = 400  # the search runs on the server, over every video of the chosen themes: wait for a pause in typing (T-520)

# What the tab opens on when this browser saved nothing, or nothing it can use.
_DEFAULT_FILTERS = {"channel": _CHANNEL_ALL_VALUE, "theme": _THEME_DEFAULT_VALUE, "search": "", "date": "all", "sort": "date_desc", "per_page": _DEFAULT_PAGE_SIZE}
# The filters a visitor leaves on are kept in this cookie and read back when the tab is rendered, so the page they reopen is
# the one they left, drawn by the request that renders the tab (T-211). The value is base64 of a JSON object: characters a
# cookie and its parsers leave alone, whatever the search term says.
_FILTERS_COOKIE = "wt_videos_filters"
_FILTERS_STORE = "videos-filters"
_MAX_SAVED_SEARCH = 200

# A raw YouTube channel id, as channels.json may list one: yt-dlp resolves it, and the tab never shows it (T-138).
_RAW_CHANNEL_ID = re.compile(r"UC[\w-]{22}")


def _is_theme_channel(channel: str) -> bool:
    """Whether a channel directory is a theme bucket: a key of ``channels.json``."""
    return channel_topics.is_theme(channel)


def _theme_label(theme: str) -> str:
    """What the Tema dropdown shows for a theme: its description from ``channels.json`` and its key.

    The key alone (``zz-food_reviews``) is a directory name. The description
    is shown first because it is what the theme is about, and the key is kept
    because it is what orders the themes and what the info line names.
    """
    description = channel_topics.theme_description(theme)
    return f"{description} ({theme})" if description and description != theme else theme


def _shown_channel_name(name) -> str:
    """A channel name as the tab may show it: blank when ``name`` is none, or is a raw channel id (``UC…``), which is not a name."""
    if not isinstance(name, str):
        return ""
    name = name.strip()
    return "" if not name or _RAW_CHANNEL_ID.fullmatch(name) else name


def _channel_label(directory: str, carried: list[str] | None = None) -> str:
    """What the tab shows for a directory of ``data/youtube/``: never a raw channel id.

    A theme reads as its label. A raw channel id (``UC…``) reads as the channel name its own videos carry, the name
    YouTube gives and the ETL stores with each record. Anything else is a name already.

    Args:
        directory: The name of the directory, which is also the value of the Canal dropdown.
        carried: The channel names the records of the directory hold.

    Returns:
        The text to show.
    """
    if _is_theme_channel(directory):
        return _theme_label(directory)
    if not _RAW_CHANNEL_ID.fullmatch(directory):
        return directory
    names = Counter(name for name in map(_shown_channel_name, carried or []) if name)
    return names.most_common(1)[0][0] if names else "Canal sin nombre"


def _extract_theme_options(channels: list[str]) -> list[dict]:
    """Build the Tema dropdown options from channel directory names.

    Args:
        channels: Raw channel names (e.g. from ``VideoManager.get_channels``).

    Returns:
        Dropdown options: ``Temas principales``, the default, then ``Todos los temas``, then one option per theme bucket,
        sorted by key. The two first are always there; when no theme bucket has data they are the only ones.
    """
    themes = sorted({ch for ch in channels if _is_theme_channel(ch)})
    return [
        {"label": _THEME_MAIN_LABEL, "value": _THEME_MAIN_VALUE},
        {"label": _THEME_ALL_LABEL, "value": _THEME_ALL_VALUE},
        *({"label": _theme_label(ch), "value": ch} for ch in themes),
    ]


def _is_main_theme_channel(channel: str) -> bool:
    """Whether a directory holds the videos of a main theme: the theme's own directory or a variant name of it."""
    return any(_channel_matches_theme(channel, theme) for theme in sorted(channel_topics.theme_names()) if channel_topics.is_main_theme(theme))


def _channel_matches_theme(channel: str, theme: str) -> bool:
    """Whether a channel directory belongs to the selected theme bucket.

    Exact match, plus the ``<theme>-*`` suffix so variant directory names of
    the same theme (the ``-videos``/``-channel`` shapes ``get_channels``
    folds) are also captured by the filter.
    """
    return channel == theme or channel.startswith(f"{theme}-")


def _read_filters_cookie(raw: str | None) -> dict:
    """The filters this browser saved, as far as the cookie can be trusted: ``{}`` when it holds nothing usable.

    Args:
        raw: The cookie's value: base64 of a JSON object, or None when there is no cookie.

    Returns:
        The keys it holds with a value of the right shape. A dropdown's value is not checked here: whether it is still
        offered depends on the data, which is ``_saved_filters``'s to say.
    """
    try:
        saved = json.loads(base64.b64decode(raw or "", validate=True).decode("utf-8"))
    except (TypeError, ValueError):
        return {}
    if not isinstance(saved, dict):
        return {}
    kept = {key: saved[key] for key in ("channel", "theme", "date", "sort") if isinstance(saved.get(key), str)}
    if isinstance(saved.get("search"), str):
        kept["search"] = saved["search"][:_MAX_SAVED_SEARCH]
    per_page = saved.get("per_page")
    if isinstance(per_page, int) and not isinstance(per_page, bool):
        kept["per_page"] = per_page
    return kept


def _saved_filters(raw: str | None, channel_options: list[dict], theme_options: list[dict]) -> dict:
    """The filters the tab opens on: what the cookie saved, each value kept only while its dropdown offers it.

    Args:
        raw: The cookie's value, or None.
        channel_options: What the Canal dropdown offers, which depends on the data on disk.
        theme_options: What the Tema dropdown offers.

    Returns:
        Every filter of ``_DEFAULT_FILTERS``, with the saved value where there is a usable one.
    """
    saved = _read_filters_cookie(raw)
    offered = {
        "channel": {option["value"] for option in channel_options},
        "theme": {option["value"] for option in theme_options},
        "date": {option["value"] for option in _DATE_OPTIONS},
        "sort": {option["value"] for option in _SORT_OPTIONS},
        "per_page": {option["value"] for option in _PER_PAGE_OPTIONS},
    }
    filters = dict(_DEFAULT_FILTERS)
    for key, values in offered.items():
        if saved.get(key) in values:
            filters[key] = saved[key]
    filters["search"] = saved.get("search", "")
    return filters


def _opening_filters(channel_options: list[dict], theme_options: list[dict]) -> dict:
    """What the tab opens on: the filters this browser saved, or the defaults.

    Outside a request, as in a test that renders the tab directly, there is no cookie to read.
    """
    raw = request.cookies.get(_FILTERS_COOKIE) if has_request_context() else None
    return _saved_filters(raw, channel_options, theme_options)


def _date_sort_key(video: dict):
    """Sort key: dated videos first (newest), undated last."""
    date_value = video.get("published_date")
    if date_value is None or pd.isna(date_value):
        return (0, datetime.min.replace(tzinfo=UTC))
    return (1, date_value)


# Matches the video id in every URL shape the ETLs emit: youtube.com/watch?v=
# (v first or after other params), /shorts/, /embed/, /live/, legacy /v/ and
# /e/, youtube-nocookie.com embeds, and youtu.be/ short links.
_YT_ID_PATTERN = re.compile(
    r"(?:youtube(?:-nocookie)?\.com/(?:watch\?(?:[\w=&%.-]*&)?v=|v/|e/|shorts/|embed/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})",
    re.IGNORECASE,
)


def _extract_youtube_id(url) -> str | None:
    """Extract the 11-character YouTube video id from a URL.

    Args:
        url: Raw video URL as stored by the ETLs (``webpage_url`` from
            yt-dlp: ``watch?v=``, ``shorts/``, ``youtu.be/`` shapes).

    Returns:
        The video id, or None when the URL is empty/unknown — callers must
        degrade gracefully (no preview button, no embed).
    """
    if not url:
        return None
    match = _YT_ID_PATTERN.search(str(url))
    return match.group(1) if match else None


# hash -> minimal record for the embed-preview modal (spec 04 F3). Cards
# register themselves at render time so the pattern-matching callback can
# resolve {"type": "wt-video-preview-btn", "index": <hash>} back to a video.
_VIDEO_REGISTRY_MAX = 5000
_video_registry: dict[str, dict] = {}


def _card_channel(video: dict) -> str:
    """The channel a card names: the name the record carries, which YouTube gives the channel, else what its directory is called on screen."""
    return _shown_channel_name(video.get("channel_name")) or video_manager.display_channel(video.get("channel") or "") or "Canal desconocido"


def _plural(count: int, one: str, many: str) -> str:
    """The Spanish noun for ``count``: ``1 vídeo``, ``2 vídeos``."""
    return one if count == 1 else many


def _format_count(count: int) -> str:
    """A count as Spanish writes it: ``1.234``, never ``1,234``."""
    return f"{count:,}".replace(",", ".")


def _register_video(video_hash: str, video: dict) -> None:
    """Remember the minimal fields a modal needs for a rendered card.

    The registry is capped: when it overflows it is cleared, which is safe
    because any card still on screen re-registers on the next container
    re-render.
    """
    if len(_video_registry) >= _VIDEO_REGISTRY_MAX:
        _video_registry.clear()
    _video_registry[video_hash] = {
        "title": video.get("title") or "Sin título",
        "url": video.get("url", ""),
        "channel": _card_channel(video),
    }


def _published_iso(video: dict) -> str | None:
    """Best-effort ISO 8601 publish timestamp for client-side NUEVO badges.

    Prefers the parsed ``published_date``; falls back to the raw
    ``published_at`` string. Returns None for undated videos (the JS skips
    cards without the attribute).
    """
    pub = video.get("published_date")
    try:
        if pub is not None and not pd.isna(pub):
            return pub.isoformat()
    except (TypeError, ValueError):
        pass
    raw = video.get("published_at")
    return str(raw) if raw else None


def _build_video_modal_content(video: dict) -> tuple:
    """Build the (title, body, footer) children for the embed-preview modal.

    Args:
        video: Minimal record from ``_video_registry`` (title, url, channel).

    Returns:
        Tuple of (modal title children, body children with a responsive
        16:9 privacy-enhanced embed, footer children with the YouTube link
        and the close button).
    """
    video_id = _extract_youtube_id(video.get("url"))
    title = video.get("title") or "Sin título"
    watch_url = video.get("url") or f"https://www.youtube.com/watch?v={video_id}"
    channel = video.get("channel", "")

    # Padding-bottom trick: a responsive 16:9 box without aspect-ratio support
    # requirements; the iframe absolutely fills it.
    body = html.Div(
        html.Iframe(
            src=f"https://www.youtube-nocookie.com/embed/{video_id}",
            title=f"Vídeo insertado: {title}",
            # "fullscreen" replaces the allowFullScreen attribute (dash 4.x
            # html.Iframe only exposes the standard allow= permission string)
            allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; fullscreen",
            style={"position": "absolute", "top": 0, "left": 0, "width": "100%", "height": "100%", "border": 0},
        ),
        style={"position": "relative", "width": "100%", "paddingBottom": "56.25%", "height": 0},
    )

    footer = html.Div(
        [
            html.Span(channel, className="text-muted small me-auto align-self-center"),
            dbc.Button("Ver en YouTube ↗", href=watch_url, target="_blank", external_link=True, color="primary", outline=True, size="sm"),
        ],
        className="d-flex w-100",
    )
    return title, body, footer


_VIDEO_CLOSE_BUTTONS = ("wt-video-modal-close", "wt-video-modal-x")  # the Cerrar of the footer and the cross of the header (T-316)


def _video_modal_update() -> tuple:
    """Open the embed modal for the card whose ▶ was clicked, close it on either of its two close buttons, leave it alone otherwise.

    The callback's first Input is pattern-matching, so it receives one n_clicks per card on screen and cannot tell
    which one changed: the click that set it running is in ``dash.ctx.triggered``, and only for the prop that did
    change. Every page change re-renders the cards and runs the callback with all of them listed there, none
    clicked yet; the modal must not move then.
    """
    untouched = (dash.no_update, dash.no_update, dash.no_update, dash.no_update)
    try:
        triggered_id = dash.ctx.triggered_id
        clicked = next((changed["value"] for changed in dash.ctx.triggered if isinstance(changed.get("value"), int) and changed["value"] >= 1), None)
        if not clicked:
            return untouched
        if triggered_id in _VIDEO_CLOSE_BUTTONS:
            return False, *untouched[1:]
        video_hash = triggered_id.get("index") if isinstance(triggered_id, dict) else None
        video = _video_registry.get(video_hash) if isinstance(video_hash, str) else None
        if video:
            title, body, footer = _build_video_modal_content(video)
            return True, title, body, footer
    except Exception as e:
        logger.error(f"Error toggling video preview modal: {error_text(e)}")
    return untouched


class VideoManager:
    """Manages video data loading and filtering."""

    DATA_TTL_SECONDS = 300  # Re-read the JSON files at most every 5 minutes

    def __init__(self):
        """Initialize the VideoManager."""
        self.video_data = {}
        self.loaded = False
        self._loaded_at = 0.0

    def _is_fresh(self) -> bool:
        """Whether the in-memory data is within the TTL window."""
        import time

        return self.loaded and (time.time() - self._loaded_at) < self.DATA_TTL_SECONDS

    def ensure_loaded(self, force_refresh: bool = False):
        """Load video data unless it is already loaded and fresh."""
        if force_refresh or not self._is_fresh():
            self.load_data()

    def load_data(self):
        """Load video data from YouTube directories."""
        import time

        logger.info("Loading video data...")
        self.video_data = {}

        youtube_path = Path(get_data_path("youtube"))
        if not youtube_path.exists():
            logger.warning(f"YouTube directory not found: {youtube_path}")
            self.loaded = True
            self._loaded_at = time.time()
            return

        # Get all channel directories
        for channel_dir in youtube_path.iterdir():
            if not channel_dir.is_dir():
                continue

            json_file = channel_dir / "youtube_videos.json"
            if not json_file.exists():
                continue

            try:
                videos = json.loads(read_text(json_file))

                if not videos:
                    continue

                # Convert to proper format
                processed_videos = []
                for video in videos:
                    # The title falls back on screen, in Spanish: a placeholder stored here would be what the card shows.
                    processed_video = {
                        "title": video.get("title") or "",
                        "url": video.get("url", ""),
                        "thumbnail": video.get("thumbnail", ""),
                        "channel": video.get("channel", ""),
                        "published_at": video.get("published_at", ""),
                        "description": video.get("description", ""),
                        "views": video.get("views", 0),
                        "length": video.get("length", 0),
                    }
                    processed_videos.append(processed_video)

                if processed_videos:
                    df = pd.DataFrame(processed_videos)
                    # Parse dates properly; rows without a parseable date are
                    # KEPT (sorted last) instead of silently dropped.
                    # ISO8601 reads every ISO stamp of a column, with its zone, with Z or without one
                    # (UTC, as every file of ours says it): given no format, pandas 3 takes ONE from
                    # the first value and answered NaT for every row of another shape, which sorted
                    # last although it was the newest (T-409).
                    df["published_date"] = pd.to_datetime(df["published_at"], errors="coerce", utc=True, format="ISO8601")
                    df = df.sort_values("published_date", ascending=False, na_position="last")

                    self.video_data[channel_dir.name] = df
                    logger.info(f"Loaded {len(df)} videos for {channel_dir.name}")

            except Exception as e:
                logger.error(f"Error loading {json_file}: {error_text(e)}")

        logger.info(f"Total channels loaded: {len(self.video_data)}")
        logger.info(f"Available channels: {list(self.video_data.keys())}")
        self.loaded = True
        self._loaded_at = time.time()

    def carried_names(self, directory: str) -> list[str]:
        """The channel names the records of a directory carry: what YouTube calls the channel, stored with each video."""
        frame = self.video_data.get(directory)
        if frame is None or "channel" not in frame.columns:
            return []
        return frame["channel"].tolist()

    def display_channel(self, directory: str) -> str:
        """What the tab shows for a directory of ``data/youtube/`` (``_channel_label``), the Canal dropdown's option included."""
        return _channel_label(directory, self.carried_names(directory))

    def get_channels(self):
        """Get a de-duplicated list of available channels.

        Channel directories can appear under variant names for the same
        channel (e.g. ``MatthewBerman`` and ``MatthewBerman-videos``); this
        folds them so each channel appears once in the dropdown.
        """
        self.ensure_loaded()
        seen: dict[str, str] = {}
        for raw in self.video_data:
            key = _canonical_channel(raw)
            if key not in seen:
                seen[key] = raw
        return list(seen.values())

    def get_channel_stats(self) -> list[dict]:
        """Per-channel summary for the 📡 Canales admin view (spec 04 F4).

        Groups variant directory names under their canonical channel (same
        fold as ``get_channels``) and returns one row per channel with its
        stored video count, the newest publish date seen and whether the
        directory is a theme bucket (a key of ``channels.json``).

        Returns:
            Rows sorted by video count (desc), each with keys
            ``channel``, ``count``, ``last_seen`` (``YYYY-MM-DD`` or None)
            and ``is_theme``.
        """
        self.ensure_loaded()
        grouped: dict[str, dict] = {}
        for raw_name in sorted(self.video_data):
            entry = grouped.setdefault(
                _canonical_channel(raw_name),
                {"channel": raw_name, "count": 0, "last_seen": None},
            )
            df = self.video_data[raw_name]
            entry["count"] += len(df)
            if "published_date" in df.columns:
                dates = df["published_date"].dropna()
                if not dates.empty:
                    newest = dates.max()
                    if entry["last_seen"] is None or newest > entry["last_seen"]:
                        entry["last_seen"] = newest

        stats = []
        for entry in grouped.values():
            last_seen = entry["last_seen"]
            stats.append(
                {
                    "channel": entry["channel"],
                    "count": entry["count"],
                    "last_seen": last_seen.strftime("%Y-%m-%d") if last_seen is not None else None,
                    "is_theme": _is_theme_channel(entry["channel"]),
                }
            )
        stats.sort(key=lambda s: (-s["count"], s["channel"].lower()))
        return stats

    def get_videos(self, channel=None, search_term=None, days_filter=None, limit=None, theme_filter=None):
        """Get filtered videos (``limit=None`` returns everything, for pagination).

        Args:
            channel: Channel directory name or ``"all"``.
            search_term: Case-insensitive substring filter on title,
                description and channel.
            days_filter: ``"all"`` or a day-count string for the date cutoff.
            limit: Max videos to return; ``None`` returns everything.
            theme_filter: Theme bucket (a key of ``channels.json``, the
                directory the ETL writes for it), ``"main"`` for the main
                themes together, or ``"all"``. Composes with ``channel`` as an
                intersection: only channels matching both selectors
                contribute videos.
        """
        self.ensure_loaded()

        all_videos = []

        # Resolve the channel selection down to a list of source directories
        if channel is None or channel == _CHANNEL_ALL_VALUE:
            source_channels = list(self.video_data.keys())
        else:
            source_channels = [channel] if channel in self.video_data else []

        # Theme filter (T-088): keep only channels under the selected theme
        # bucket; applied where channel selection happens so it composes with
        # the search/date filters downstream.
        if theme_filter == _THEME_MAIN_VALUE:
            source_channels = [ch for ch in source_channels if _is_main_theme_channel(ch)]
        elif theme_filter and theme_filter != _THEME_ALL_VALUE:
            source_channels = [ch for ch in source_channels if _channel_matches_theme(ch, theme_filter)]

        for ch_name in source_channels:
            df = self.video_data[ch_name]
            for video in df.to_dict("records"):
                video_dict = video.copy()
                # The name the record carries, for the card to show and the search to match; ``channel`` stays the directory,
                # which is what the Canal dropdown holds.
                video_dict["channel_name"] = str(video.get("channel") or "").strip()
                video_dict["channel"] = ch_name
                all_videos.append(video_dict)

        logger.debug(f"Retrieved {len(all_videos)} videos for channel '{channel}' (theme '{theme_filter}')")

        # De-duplicate by URL: the same video can appear under two channel
        # directories when a channel was fetched under variant names.
        seen_urls: set[str] = set()
        deduped: list[dict] = []
        for video in all_videos:
            url = video.get("url")
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            deduped.append(video)
        if len(deduped) != len(all_videos):
            logger.info(f"De-duplicated {len(all_videos) - len(deduped)} duplicate video(s) by URL")
        all_videos = deduped

        # Apply search filter
        if search_term and search_term.strip():
            search_lower = search_term.lower().strip()
            filtered_videos = []
            for video in all_videos:
                haystack = " ".join(str(video.get(key) or "") for key in ("title", "description", "channel", "channel_name")).lower()
                if search_lower in haystack:
                    filtered_videos.append(video)
            all_videos = filtered_videos
            logger.debug(f"After search filter: {len(all_videos)} videos")

        # Apply date filter
        if days_filter and days_filter != "all":
            try:
                days = int(days_filter)
                cutoff_date = datetime.now(UTC) - pd.Timedelta(days=days)
                filtered_videos = []
                for video in all_videos:
                    pub_date = video.get("published_date")
                    if pd.notna(pub_date) and pub_date >= cutoff_date:
                        filtered_videos.append(video)
                all_videos = filtered_videos
                logger.debug(f"After date filter: {len(all_videos)} videos")
            except ValueError:
                pass

        # Sort by date (newest first; undated videos last)
        all_videos.sort(key=_date_sort_key, reverse=True)

        # Apply limit
        return all_videos[:limit] if limit else all_videos


# Global video manager instance
video_manager = VideoManager()


def _format_duration(length) -> str | None:
    """Normalize a duration (seconds or 'HH:MM:SS'/'MM:SS') to 'H:MM:SS'/'M:SS'."""
    if length in (None, "", 0, "0"):
        return None
    try:
        if isinstance(length, str) and ":" in length:
            parts = [int(p) for p in length.split(":")]
            seconds = sum(part * 60**i for i, part in enumerate(reversed(parts)))
        else:
            seconds = int(float(length))
        if seconds <= 0:
            return None
        h, rem = divmod(seconds, 3600)
        m, s = divmod(rem, 60)
        return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
    except (ValueError, TypeError):
        return None


def _format_views(views) -> str | None:
    """Format a view count compactly ('12K visitas', '1,2M visitas')."""
    try:
        count = int(float(views))
    except (ValueError, TypeError):
        return None
    if count <= 0:
        return None
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}".replace(".", ",") + "M visitas"
    if count >= 1_000:
        return f"{count / 1_000:.0f}K visitas"
    return f"{count} visitas"


class _LazyImage(html.Img):
    """An ``html.Img`` that also takes ``loading``: dash 4.1.0 leaves the attribute out of its list, and the browser is the one that reads it (T-326)."""

    def __init__(self, **kwargs: Any) -> None:
        loading = kwargs.pop("loading", None)
        super().__init__(**kwargs)
        if loading is not None:
            self._prop_names.append("loading")  # the list is the instance's own, and it is what ``to_plotly_json`` reads
            self.loading = loading


def create_video_card(video):
    """Create a video card component.

    Cards carry ``data-video-hash`` (md5 of the URL) so ``video_state.js``
    can persist 👁 seen / ▶ watch-later state in localStorage (spec 04 F1).
    """
    thumbnail_url = video.get("thumbnail", "")
    duration = _format_duration(video.get("length"))
    views = _format_views(video.get("views"))
    video_hash = hashlib.md5((video.get("url") or video.get("title", "")).encode("utf-8")).hexdigest()
    video_id = _extract_youtube_id(video.get("url"))
    published_iso = _published_iso(video)

    # The modal callback resolves this card's video via the registry (spec 04 F3)
    _register_video(video_hash, video)

    # Circular ▶ overlay on the thumbnail: opens the in-dashboard embed modal
    # (spec 04 F3). Only rendered when the URL yields a video id.
    preview_button = (
        html.Button(
            "▶",
            id={"type": "wt-video-preview-btn", "index": video_hash},
            className="wt-video-preview-btn",
            title="Vista previa (embed en el dashboard)",
            type="button",
            style={
                "position": "absolute",
                "top": "50%",
                "left": "50%",
                "transform": "translate(-50%, -50%)",
                "width": "44px",
                "height": "44px",
                "borderRadius": "50%",
                "backgroundColor": "rgba(0,0,0,.55)",
                "border": "2px solid rgba(255,255,255,.85)",
                "color": "#fff",
                "fontSize": "1rem",
                "lineHeight": 1,
                "display": "flex",
                "alignItems": "center",
                "justifyContent": "center",
                "cursor": "pointer",
                "padding": 0,
                "zIndex": 2,
            },
        )
        if video_id
        else None
    )

    # Thumbnail. It loads lazily (T-326): a page holds 48 cards and asked YouTube for every thumbnail at each
    # opening, and the ones of videos that no longer exist answer 404. The image is decorative, so it has no alt.
    if thumbnail_url:
        thumbnail = html.Div(
            [
                _LazyImage(
                    src=thumbnail_url,
                    alt="",
                    loading="lazy",
                    style={
                        "width": "100%",
                        "height": "180px",
                        "objectFit": "cover",
                        "borderRadius": "8px 8px 0 0",
                    },
                    className="card-img-top",
                ),
                html.Span(
                    duration,
                    style={
                        "position": "absolute",
                        "bottom": "8px",
                        "right": "8px",
                        "backgroundColor": "rgba(0,0,0,.75)",
                        "color": "#fff",
                        "fontSize": "0.72rem",
                        "padding": "1px 6px",
                        "borderRadius": "4px",
                    },
                )
                if duration
                else None,
                preview_button,
            ],
            style={"position": "relative"},
        )
    else:
        thumbnail = html.Div(
            [
                icon("video", style={"fontSize": "2rem", "color": "#A37FFF"}),
                html.Br(),
                html.Span("Vídeo", style={"color": "#A37FFF"}),
                preview_button,
            ],
            style={
                "position": "relative",
                "height": "180px",
                "display": "flex",
                "flexDirection": "column",
                "alignItems": "center",
                "justifyContent": "center",
                "backgroundColor": "#3C3970",
                "borderRadius": "8px 8px 0 0",
            },
        )

    channel_line = _card_channel(video)
    if views:
        channel_line = f"{channel_line} · {views}"

    return dbc.Col(
        # html.Div wrapper carries the data-* attribute (dbc components don't
        # accept wildcards); video_state.js keys on it
        html.Div(
            dbc.Card(
                [
                    thumbnail,
                    dbc.CardBody(
                        [
                            html.H6(
                                html.A(
                                    video.get("title") or "Sin título",
                                    href=video.get("url", "#"),
                                    target="_blank",
                                    style={
                                        "color": "#A37FFF",
                                        "textDecoration": "none",
                                    },
                                ),
                                className="card-title",
                                style={
                                    "fontSize": "0.9rem",
                                    "overflow": "hidden",
                                    "textOverflow": "ellipsis",
                                    "display": "-webkit-box",
                                    "-webkitLineClamp": "2",
                                    "-webkitBoxOrient": "vertical",
                                    "height": "2.5em",
                                    "marginBottom": "0.5rem",
                                },
                            ),
                            html.P(
                                channel_line,
                                className="card-text text-muted",
                                style={"fontSize": "0.8rem", "marginBottom": "0.25rem"},
                            ),
                            html.P(
                                (video.get("published_at", "")[:10] if video.get("published_at") else "Sin fecha"),
                                className="card-text text-muted",
                                style={"fontSize": "0.8rem", "marginBottom": "0"},
                            ),
                            html.Div(
                                [
                                    html.Button(
                                        "👁",
                                        className="btn btn-sm btn-outline-secondary wt-video-seen-btn p-1",
                                        title="Marcar como visto",
                                        type="button",
                                    ),
                                    html.Button(
                                        "▶",
                                        className="btn btn-sm btn-outline-secondary wt-video-later-btn p-1 ms-1",
                                        title="Ver más tarde",
                                        type="button",
                                    ),
                                ],
                                className="mt-2",
                            ),
                        ]
                    ),
                ],
                className="h-100",
            ),
            # html wrapper carries the data-* attribute (dbc components don't
            # accept wildcards); video_state.js keys on it
            className="h-100",
            **{
                "data-video-hash": video_hash,
                # Consumed by video_state.js for the NUEVO badge (spec 04 F5);
                # empty on undated cards, which the script then skips.
                "data-published-at": published_iso or "",
            },
        ),
        xs=12,
        sm=6,
        md=4,
        lg=3,
        xl=3,
        className="mb-3",
    )


def _video_cards(videos: list[dict]) -> list:
    """A card per video; one that fails to build gets a card that says so, instead of taking the page down with it."""
    cards = []
    for video in videos:
        try:
            cards.append(create_video_card(video))
        except Exception as e:
            logger.error("Video card failed for %s: %s", video.get("url") or video.get("title"), error_text(e))
            cards.append(
                dbc.Col(
                    dbc.Card(
                        dbc.CardBody(
                            [
                                html.H6("No se pudo cargar el vídeo", className="card-title"),
                                html.P(f"Con este registro: {video.get('title') or 'Sin título'}", className="card-text"),
                                html.Small(f"Error: {error_text(e)}", className="text-danger"),
                            ]
                        ),
                        className="h-100",
                    ),
                    xs=12,
                    sm=6,
                    md=4,
                    lg=3,
                    xl=3,
                    className="mb-3",
                )
            )
    return cards


def _scope_text(channel: str, theme: str) -> str:
    """``de`` what the page shows videos of: the themes, the theme or the channel the filters name."""
    if channel == _CHANNEL_ALL_VALUE and theme == _THEME_MAIN_VALUE:
        return "de los temas principales"
    if channel == _CHANNEL_ALL_VALUE and theme == _THEME_ALL_VALUE:
        return "de todos los temas"
    parts = []
    if channel != _CHANNEL_ALL_VALUE:
        parts.append(f"del canal «{video_manager.display_channel(channel)}»")
    if theme == _THEME_MAIN_VALUE:
        parts.append("de los temas principales")
    elif theme != _THEME_ALL_VALUE:
        parts.append(f"del tema «{_theme_label(theme)}»")
    return " y ".join(parts)


def _count_line(shown: int, total: int, scope: str, search_term, date_filter) -> html.Div:
    """The line that counts the videos on screen (T-220).

    The verb and the number are spans of their own, ``wt-video-shown-verb`` and ``wt-video-shown``: the seen / watch-later
    filters of ``video_state.js`` hide cards the server knows nothing of, and the script rewrites both to what it left
    visible. A line that said 48 over 48 hidden cards is the defect. Spaces of their own separate the three, so that
    the line reads the same as text (copied, or read aloud) as it does on screen.

    Args:
        shown: How many videos this page holds.
        total: How many videos the filters match, on every page.
        scope: What ``_scope_text`` says the filters select.
        search_term: The search box, empty or None when unused.
        date_filter: The date window, in days, or ``all``.

    Returns:
        The count line.
    """
    notes = []
    if search_term:
        notes.append(f"que contienen «{search_term}»")
    if date_filter and date_filter != "all":
        notes.append(f"de los últimos {date_filter} días")
    suffix = f" ({', '.join(notes)})" if notes else ""
    return html.Div(
        [
            html.Span("📺 Se muestra" if shown == 1 else "📺 Se muestran", id="wt-video-shown-verb"),
            " ",
            html.Span(shown, id="wt-video-shown"),
            " ",
            f"de {total} {_plural(total, 'vídeo', 'vídeos')} {scope}{suffix}",
        ],
        id="videos-count-line",
        className="alert alert-success mb-3",
        role="status",
    )


def _video_page(channel: str | None, theme: str | None, search_term: str | None, date_filter: str | None, sort_by: str | None, items_per_page: int | None, page: int = 1) -> tuple[list, html.Div | None, int]:
    """One page of videos under the filters: (what the container shows, the pager under it, the page it is).

    The pager is ``None`` on a single page. The layout draws the opening page with this and the controller every
    page after a change, so the tab lands on what the controller would paint for it and nothing is left for a
    callback to paint again (T-211).
    """
    channel = channel or _CHANNEL_ALL_VALUE
    theme = theme or _THEME_DEFAULT_VALUE
    items_per_page = items_per_page or _DEFAULT_PAGE_SIZE

    # Full filtered dataset (no cap) so pagination reaches history
    videos = video_manager.get_videos(channel=channel, search_term=search_term, days_filter=date_filter, limit=None, theme_filter=theme)

    if not videos:
        return [dbc.Alert("No hay vídeos que cumplan estos filtros.", color="info")], None, 1

    # Sort order (spec 04 F2): date desc (default, undated last), date asc, views
    def _view_count(v: dict) -> int:
        raw = v.get("view_count") or v.get("views") or 0
        try:
            return int(str(raw).replace(",", "").replace(".", "")) if raw else 0
        except (TypeError, ValueError):
            return 0

    if sort_by == "date_asc":
        videos.sort(key=_date_sort_key, reverse=False)
    elif sort_by == "most_viewed":
        videos.sort(key=lambda v: (_view_count(v), _date_sort_key(v)), reverse=True)
    else:
        videos.sort(key=_date_sort_key, reverse=True)

    # Shared pagination helper: slice one page and clamp it into range
    page_videos, total_pages, page = paginate(videos, page, items_per_page)

    pagination = None
    if total_pages > 1:
        # Pattern-matching ids: the callback uses Input({"type": ...}, ALL)
        # because these buttons only exist once pagination renders — a
        # literal id in the Input would dead-lock the whole callback
        # until the buttons appear.
        pagination = html.Div(
            [
                dbc.Button("« Anterior", id={"type": "videos-page-btn", "dir": "prev"}, color="secondary", outline=True, size="sm", disabled=(page <= 1), className="me-2"),
                html.Span(f"Página {page} de {total_pages} · {len(videos)} vídeos", className="align-self-center text-muted small me-2"),
                dbc.Button("Siguiente »", id={"type": "videos-page-btn", "dir": "next"}, color="secondary", outline=True, size="sm", disabled=(page >= total_pages)),
            ],
            className="d-flex justify-content-center",
        )

    content = [
        _count_line(len(page_videos), len(videos), _scope_text(channel, theme), search_term, date_filter),
        html.Div(_video_cards(page_videos), className="row"),
    ]

    return content, pagination, page


def _video_modal_layout():
    """The embed-preview modal shell (spec 04 F3); content filled per video."""
    return dbc.Modal(
        [
            # T-316: the cross is the dashboard's own, «Cerrar» for a screen reader: the one dbc 2.0.4 draws with
            # close_button=True says "Close" and takes no label for it. A static Input, like the footer's button.
            dbc.ModalHeader(
                [dbc.ModalTitle(id="wt-video-modal-title"), html.Button("", id="wt-video-modal-x", type="button", className="btn-close", n_clicks=0, **cast(dict[str, Any], {"aria-label": "Cerrar"}))],
                close_button=False,
            ),
            dbc.ModalBody(id="wt-video-modal-body"),
            # The close button must exist statically in the layout: a Dash
            # callback Input with a string id that only appears inside another
            # callback's output raises ReferenceError in the renderer.
            dbc.ModalFooter(
                [
                    html.Div(id="wt-video-modal-footer", className="d-flex w-100 align-items-center"),
                    dbc.Button("Cerrar", id="wt-video-modal-close", color="secondary", outline=True, size="sm", className="ms-2"),
                ]
            ),
        ],
        id="wt-video-modal",
        is_open=False,
        size="lg",
        centered=True,
        scrollable=True,
    )


def _channels_admin_section(stats: list[dict]) -> dbc.Card:
    """Build the read-only 📡 Canales summary card (spec 04 F4).

    Args:
        stats: Rows from ``VideoManager.get_channel_stats()``.

    Returns:
        Dark themed card with a compact table: channel, type (theme bucket
        vs real channel), stored video count and last publish date seen.
    """
    if not stats:
        return dbc.Card(dbc.CardBody("Sin canales cargados."), className="border-0 shadow-sm mb-3")

    total_videos = sum(s["count"] for s in stats)
    theme_count = sum(1 for s in stats if s["is_theme"])
    rows = [
        html.Tr(
            [
                # The name on screen, not the directory: a theme reads as its label and a raw channel id never shows (T-138).
                html.Td(html.Span(video_manager.display_channel(s["channel"]), className="fw-bold" if s["is_theme"] else "")),
                html.Td(dbc.Badge("tema", color="info", pill=True, className="fw-normal") if s["is_theme"] else dbc.Badge("canal", color="secondary", pill=True, className="fw-normal")),
                html.Td(_format_count(s["count"]), className="text-end"),
                html.Td(s["last_seen"] or "—", className="small text-muted"),
            ]
        )
        for s in stats
    ]
    table = dbc.Table(
        [html.Thead(html.Tr([html.Th("Canal"), html.Th("Tipo"), html.Th("Vídeos"), html.Th("Último vídeo")]))] + [html.Tbody(rows)],
        bordered=True,
        hover=True,
        striped=True,
        size="sm",
        color="dark",
        className="mb-0",
    )
    return dbc.Card(
        [
            dbc.CardHeader(
                html.Span(
                    [
                        f"{len(stats)} {_plural(len(stats), 'canal', 'canales')} · {_format_count(total_videos)} {_plural(total_videos, 'vídeo', 'vídeos')} · ",
                        html.Span(f"{theme_count} {_plural(theme_count, 'tema', 'temas')}", className="text-muted small"),
                    ],
                    className="small",
                )
            ),
            dbc.CardBody(html.Div(table, style={"maxHeight": "420px", "overflowY": "auto"}), className="p-2"),
        ],
        className="mb-3",
    )


# The ETL behind this tab and how production runs it. The empty state names
# both: it used to send the user to youtube_shorts_etl, which no longer exists.
# A cycle does not run the ETL itself but its group entry scripts (theme_groups,
# one process per group, T-174), and the orchestrator derives each log name
# from the script's name.
_YOUTUBE_ETL_SCRIPT = "src/etl/goldigging/goldigging_youtube_posts.py"
_YOUTUBE_GROUP_SCRIPTS = tuple(f"src/etl/goldigging/{entry_script(group)}" for group in GROUPS)
_YOUTUBE_GROUP_LOGS = tuple(f"logs/{Path(script).stem}.log" for script in _YOUTUBE_GROUP_SCRIPTS)
_YOUTUBE_OUTPUT_PATH = "data/youtube/<theme>/youtube_videos.json"
_ORCHESTRATOR_SCRIPT = "run_all_etl_orchestrator.py"


def _page_size_selector(value: int) -> dbc.Col:
    """The page-size selector of this tab, in Spanish: the shared one is labelled in English for every tab."""
    return dbc.Col(
        [
            html.Label("Por página:", className="form-label small"),
            dcc.Dropdown(
                id="videos-items-per-page-select",
                options=_PER_PAGE_OPTIONS,
                value=value,
                clearable=False,
                labels=DROPDOWN_LABELS,
                className="mb-3 form-select form-select-sm",
                style={"minWidth": "120px"},
            ),
        ],
        width=12,
        md=2,
    )


def render_videos_tab():
    """Render the videos tab: the filters this browser left on, and the page they select."""
    # Load available channels
    channels = video_manager.get_channels()

    if not channels:
        return html.Div(
            [
                html.H3("Videos", className="mb-3"),
                dbc.Card(
                    dbc.CardBody(
                        [
                            html.Div(
                                icon("video-off", "text-muted", style={"fontSize": "3rem"}),
                                className="text-center mb-3",
                            ),
                            html.H5("No hay datos de vídeos", className="text-center mb-2"),
                            html.P(
                                [
                                    f"Esta pestaña muestra lo que escribe {Path(_YOUTUBE_ETL_SCRIPT).name} bajo {_YOUTUBE_OUTPUT_PATH}. ",
                                    f"En producción el orquestador ({_ORCHESTRATOR_SCRIPT}) lo ejecuta en cada ciclo de ETL en {len(_YOUTUBE_GROUP_SCRIPTS)} grupos, uno por proceso ({', '.join(Path(script).name for script in _YOUTUBE_GROUP_SCRIPTS)}), "
                                    f"así que la pestaña se llena sola tras el siguiente; sus registros son {', '.join(_YOUTUBE_GROUP_LOGS)}. ",
                                    "Para ejecutarlo a mano desde la raíz del proyecto, añade --topics <tema> para un solo tema:",
                                    html.Br(),
                                    html.Code(f"uv run python {_YOUTUBE_ETL_SCRIPT}", className="small"),
                                ],
                                className="text-muted text-center mb-0",
                            ),
                        ]
                    ),
                    className="border-0 shadow-sm",
                ),
            ]
        )

    # Canal options: theme buckets first, each under the name it has on screen, never its bare key (T-138)
    categories = [ch for ch in sorted(channels) if _is_theme_channel(ch)]
    others = [ch for ch in sorted(channels) if ch not in categories]
    ordered_channels = categories + others
    channel_options = [{"label": _CHANNEL_ALL_LABEL, "value": _CHANNEL_ALL_VALUE}]
    channel_options.extend({"label": video_manager.display_channel(ch), "value": ch} for ch in ordered_channels)

    # Tema dropdown options (T-088): the main themes, which the tab opens on, then the whole feed, then one per theme bucket
    theme_options = _extract_theme_options(channels)

    # What this browser left on, so the tab reopens as it was closed; the defaults on a first visit.
    filters = _opening_filters(channel_options, theme_options)

    # The opening page, drawn here as the controller draws it (T-211): when the tab lands the controller has
    # nothing left to paint, and the pager is there from the start.
    opening, pagination, _ = _video_page(filters["channel"], filters["theme"], filters["search"] or None, filters["date"], filters["sort"], filters["per_page"])

    return html.Div(
        [
            html.H3("Videos", className="mb-3"),
            # Filtros
            dbc.Row(
                [
                    dbc.Col(
                        [
                            html.Label("Canal:", className="form-label small"),
                            dcc.Dropdown(
                                id="video-channel-dropdown-new",
                                options=channel_options,
                                value=filters["channel"],
                                placeholder="Elige un canal",
                                clearable=False,
                                labels=DROPDOWN_LABELS,
                                className="mb-3",
                            ),
                        ],
                        width=12,
                        md=3,
                    ),
                    dbc.Col(
                        [
                            html.Label("Tema:", className="form-label small"),
                            dcc.Dropdown(
                                id="videos-theme-dropdown",
                                options=theme_options,
                                value=filters["theme"],
                                placeholder=_THEME_MAIN_LABEL,
                                clearable=False,
                                labels=DROPDOWN_LABELS,
                                className="mb-3",
                            ),
                        ],
                        width=12,
                        md=3,
                    ),
                    dbc.Col(
                        [
                            html.Label("Buscar:", className="form-label small"),
                            # dbc.Input is the <input> itself: dcc.Input left a 211 px box whatever the column's width (T-289)
                            dbc.Input(
                                id="video-search-input-new",
                                placeholder="Buscar vídeos…",
                                type="text",
                                value=filters["search"] or None,
                                debounce=SEARCH_DEBOUNCE_MS,
                                className="mb-3",
                            ),
                        ],
                        width=12,
                        md=3,
                    ),
                    dbc.Col(
                        [
                            html.Label("Fecha:", className="form-label small"),
                            dcc.Dropdown(
                                id="video-date-filter-new",
                                options=_DATE_OPTIONS,
                                value=filters["date"],
                                clearable=False,
                                labels=DROPDOWN_LABELS,
                                className="mb-3",
                            ),
                        ],
                        width=12,
                        md=3,
                    ),
                    dbc.Col(
                        [
                            html.Label("Orden:", className="form-label small"),
                            dcc.Dropdown(
                                id="videos-sort-by",
                                options=_SORT_OPTIONS,
                                value=filters["sort"],
                                clearable=False,
                                labels=DROPDOWN_LABELS,
                                className="mb-3",
                            ),
                        ],
                        width=12,
                        md=3,
                    ),
                    _page_size_selector(filters["per_page"]),
                    dbc.Col(
                        [
                            html.Label("Preset:", className="form-label small"),
                            dcc.Dropdown(id="videos-preset-selector", options=[], placeholder="Presets guardados…", clearable=True, labels=DROPDOWN_LABELS, className="mb-3"),
                        ],
                        width=12,
                        md=3,
                    ),
                    dbc.Col(
                        html.Div(
                            [
                                dbc.Button(
                                    "💾 Guardar preset",
                                    id="videos-preset-save",
                                    color="secondary",
                                    outline=True,
                                    size="sm",
                                    title="Guarda los filtros actuales como preset (persiste en este navegador)",
                                    className="me-2",
                                ),
                                dbc.Button(
                                    "🔄 Actualizar",
                                    id="videos-refresh-button",
                                    color="secondary",
                                    outline=True,
                                    size="sm",
                                    title="Vuelve a leer los ficheros del ETL (salta la caché de 5 minutos)",
                                    n_clicks=0,
                                ),
                            ],
                            className="d-flex flex-wrap mb-3",
                        ),
                        # The buttons sit at the foot of the dropdowns beside them
                        width=12,
                        md=4,
                        className="align-self-end",
                    ),
                ],
                className="mb-3",
            ),
            # Seen / watch-later filters and the NUEVO count (T-220), filled client-side by video_state.js
            html.Div(id="videos-state-toolbar", className="mb-3"),
            # Channels admin view (spec 04 F4): read-only summary table, collapsed
            html.Div(
                [
                    dbc.Button(
                        f"📡 Canales ({len(ordered_channels)})",
                        id="videos-channels-toggle",
                        color="secondary",
                        outline=True,
                        size="sm",
                        className="mb-2",
                        title="Resumen por canal: número de vídeos y fecha del último",
                    ),
                    dbc.Collapse(
                        _channels_admin_section(video_manager.get_channel_stats()),
                        id="videos-channels-collapse",
                        is_open=False,
                    ),
                ]
            ),
            # Current page for pagination (server-side slice)
            dcc.Store(id="videos-page", data=1),
            # Saved filter presets, persisted across sessions (spec 15 M3)
            dcc.Store(id="videos-presets", storage_type="local", data={}),
            # The filters on screen, written by the callback that keeps them in the cookie
            dcc.Store(id=_FILTERS_STORE),
            # Videos container - paginated, updates via the combined callback
            html.Div(
                id="videos-container",
                className="row",
                children=opening,
            ),
            # Pagination info
            html.Div(id="videos-pagination", className="d-flex justify-content-center mt-3", children=pagination),
            # Embed-preview modal (spec 04 F3): opened by the ▶ overlay on a
            # card thumbnail; title/body/footer are rebuilt per video by
            # toggle_video_preview_modal.
            _video_modal_layout(),
        ]
    )


def _option_label(options: list[dict], value, fallback: str) -> str:
    """What an option list shows for ``value``, or ``fallback`` when it has no such option."""
    return next((str(option["label"]) for option in options if option.get("value") == value), fallback)


def _preset_name(channel: str | None, theme: str | None, date_filter: str | None, sort_by: str | None, search_term: str | None = None) -> str:
    """The name a preset is saved under: its filters, in the words their dropdowns show.

    The name used to join raw values (``all · zz-porros · 7d · date_desc``), which is what the Preset dropdown then
    lists. The theme is part of the name only when the whole feed is not selected, and the search term is its last
    part (T-138): two presets that differ only by it are two presets, and must not overwrite each other. Presets
    saved before keep the names they were saved under: a name is only read, never rebuilt.

    Args:
        channel: The Canal dropdown's value, as it is shown on screen.
        theme: The Tema dropdown's value (a key of ``channels.json``, ``main`` or ``all``).
        date_filter: The date window, in days, or ``all``.
        sort_by: The sort order.
        search_term: The search box, or None when empty.

    Returns:
        The preset's name in the ``videos-presets`` store.
    """
    parts = [channel if channel and channel != _CHANNEL_ALL_VALUE else _CHANNEL_ALL_LABEL]
    if theme and theme != _THEME_ALL_VALUE:
        parts.append(_THEME_MAIN_LABEL if theme == _THEME_MAIN_VALUE else _theme_label(theme))
    parts.append(_option_label(_DATE_OPTIONS, date_filter, _DATE_OPTIONS[0]["label"]))
    parts.append(_option_label(_SORT_OPTIONS, sort_by, _SORT_OPTIONS[0]["label"]))
    if search_term and search_term.strip():
        parts.append(f"«{search_term.strip()}»")
    return " · ".join(parts)


def _preset_page_size(preset: dict) -> int | None:
    """The page size a saved preset stores, or None when it stores no usable one.

    Presets have always saved ``per_page`` from the page-size selector's own
    options. One without a positive integer there (hand-edited, or written by
    another layout) leaves the selector as it is instead of guessing.

    Args:
        preset: One entry of the ``videos-presets`` store.

    Returns:
        The stored page size, or None to leave the selector untouched.
    """
    per_page = preset.get("per_page")
    if isinstance(per_page, int) and not isinstance(per_page, bool) and per_page > 0:
        return per_page
    return None


# The dropdowns the controller reads. None of them can be cleared, so a missing value is never a choice of the user's.
_FILTER_DROPDOWNS = ("video-channel-dropdown-new", "videos-theme-dropdown", "video-date-filter-new", "videos-sort-by", "videos-items-per-page-select")


def _tab_just_landed(triggered: list[dict]) -> bool:
    """Whether the request carries no action of the user's: the tab landing, not a filter changing.

    What the renderer reports then: no changed prop (its call as the components mount), buttons just inserted
    (``n_clicks`` still ``None``), or a dropdown that lost its value as it mounted because the layout gave it one
    missing from its options. None of the dropdowns can be cleared, so such a ``None`` is a reset and not a choice,
    and the layout already shows the page the defaults paint: there is nothing to redo (T-211).
    """
    lost_values = {f"{ident}.value" for ident in _FILTER_DROPDOWNS}
    return all(entry.get("value") is None and (str(entry.get("prop_id")) in lost_values or str(entry.get("prop_id")) == "." or str(entry.get("prop_id")).endswith(".n_clicks")) for entry in triggered)


def register_video_callbacks(app):
    """Register video callbacks for filtering and pagination."""

    # Channels admin view (spec 04 F4): show/hide the read-only summary table
    @app.callback(
        Output("videos-channels-collapse", "is_open"),
        Input("videos-channels-toggle", "n_clicks"),
        prevent_initial_call=True,
    )
    def toggle_videos_channels_section(n_clicks):
        """Toggle the 📡 Canales collapsible (odd clicks open)."""
        return bool(n_clicks and n_clicks % 2)

    @app.callback(
        Output("videos-container", "children"),
        Output("videos-pagination", "children"),
        Output("videos-page", "data"),
        Input("video-channel-dropdown-new", "value"),
        Input("videos-theme-dropdown", "value"),
        Input("video-search-input-new", "value"),
        Input("video-date-filter-new", "value"),
        Input("videos-sort-by", "value"),
        Input("videos-items-per-page-select", "value"),
        Input("videos-refresh-button", "n_clicks"),
        Input({"type": "videos-page-btn", "dir": ALL}, "n_clicks"),
        State("videos-page", "data"),
        # The layout draws the opening page itself: a call for it would paint the same again (T-211).
        prevent_initial_call=True,
    )
    def update_videos_combined(
        selected_channel,
        selected_theme,
        search_term,
        date_filter,
        sort_by,
        items_per_page,
        refresh_clicks,
        page_btn_clicks,
        current_page,
    ):
        """Update videos with filters + real pagination (prev/next)."""
        try:
            triggered = dash.callback_context.triggered
            if _tab_just_landed(triggered):
                return dash.no_update, dash.no_update, dash.no_update  # what is on screen is already the answer

            changed = str(triggered[0]["prop_id"]).split(".")[0] if triggered else ""
            # Pattern-matching triggers arrive as JSON dicts
            if changed.startswith("{"):
                try:
                    payload = json.loads(changed)
                except ValueError:
                    payload = {}
                triggered_id = payload.get("type", "")
                direction = payload.get("dir")
            else:
                triggered_id = changed
                direction = None

            if triggered_id == "videos-refresh-button":
                video_manager.ensure_loaded(force_refresh=True)

            # Any filter change resets to page 1; prev/next move within range
            if triggered_id == "videos-page-btn" and direction == "prev":
                page = max(1, (current_page or 1) - 1)
            elif triggered_id == "videos-page-btn" and direction == "next":
                page = (current_page or 1) + 1
            else:
                page = 1

            return _video_page(selected_channel, selected_theme, search_term, date_filter, sort_by, items_per_page, page)

        except Exception as e:
            logger.error(f"Error updating videos: {error_text(e)}")
            return [dbc.Alert(f"Error al cargar los vídeos: {error_text(e)}", color="danger")], None, 1

    # Embed-preview modal (spec 04 F3): one callback owns every modal output.
    # Pattern-matching Input on the per-card ▶ overlay buttons + the modal's
    # two close buttons (the footer's Cerrar and the header's cross, T-316);
    # is_open toggles and the content is rebuilt per video.
    @app.callback(
        Output("wt-video-modal", "is_open"),
        Output("wt-video-modal-title", "children"),
        Output("wt-video-modal-body", "children"),
        Output("wt-video-modal-footer", "children"),
        Input({"type": "wt-video-preview-btn", "index": ALL}, "n_clicks"),
        Input("wt-video-modal-close", "n_clicks"),
        Input("wt-video-modal-x", "n_clicks"),
        prevent_initial_call=True,
    )
    def toggle_video_preview_modal(preview_clicks, close_clicks, cross_clicks):
        """Open the embed modal for the clicked card, or close it."""
        # The arguments are not read: the first one is the list of every card's
        # n_clicks, which does not say which card was clicked, and the click that
        # closed the modal is told by the context as well.
        return _video_modal_update()

    # Register client-side callback for items-per-page preference saving
    register_items_per_page_callback("videos")

    # Populate preset options from the localStorage store (also on page load)
    app.clientside_callback(
        """
        function(ts, presets) {
            if (!presets) return window.dash_clientside.no_update;
            return Object.keys(presets).map(function(name) {
                return {label: name, value: name};
            });
        }
        """,
        Output("videos-preset-selector", "options", allow_duplicate=True),
        Input("videos-presets", "modified_timestamp"),
        State("videos-presets", "data"),
        prevent_initial_call=True,
    )

    # Filter presets (spec 15 M3): save current filters, apply — persisted
    # in localStorage via the videos-presets Store. The theme is one of the
    # filters (T-138): applied without it, a preset saved with one would show
    # other videos than it was saved for. So is the search term: a preset that
    # left it out showed more videos than it was saved for.
    @app.callback(
        [Output("videos-presets", "data"), Output("videos-preset-selector", "options"), Output("videos-preset-selector", "value")],
        Input("videos-preset-save", "n_clicks"),
        [
            State("videos-presets", "data"),
            State("video-channel-dropdown-new", "value"),
            State("videos-theme-dropdown", "value"),
            State("video-date-filter-new", "value"),
            State("videos-sort-by", "value"),
            State("videos-items-per-page-select", "value"),
            State("video-search-input-new", "value"),
        ],
        prevent_initial_call=True,
    )
    def save_videos_preset(save_clicks, presets, channel, theme, date_filter, sort_by, per_page, search_term):
        """Persist the current filter combo as a named preset."""
        try:
            presets = presets or {}
            search_term = (search_term or "").strip()
            # The preset's name says the channel as the tab does, so a raw channel id never reaches the dropdown.
            shown_channel = video_manager.display_channel(channel) if channel and channel != _CHANNEL_ALL_VALUE else channel
            name = _preset_name(shown_channel, theme, date_filter, sort_by, search_term)
            presets[name] = {
                "channel": channel or _CHANNEL_ALL_VALUE,
                "theme": theme or _THEME_ALL_VALUE,
                "date": date_filter or "all",
                "sort": sort_by or "date_desc",
                "per_page": per_page or _DEFAULT_PAGE_SIZE,
                "search": search_term,
            }
            options = [{"label": n, "value": n} for n in presets]
            return presets, options, name
        except Exception as e:
            logger.error(f"Error saving videos preset: {error_text(e)}")
            return dash.no_update, dash.no_update, dash.no_update

    @app.callback(
        [
            Output("video-channel-dropdown-new", "value"),
            Output("videos-theme-dropdown", "value"),
            Output("video-date-filter-new", "value"),
            Output("videos-sort-by", "value"),
            Output("video-search-input-new", "value"),
            # The page size is the selector's value, which the clientside
            # callback registered by register_items_per_page_callback also
            # writes (it echoes the value to persist it): a second writer, so
            # it opts in as a duplicate.
            Output("videos-items-per-page-select", "value", allow_duplicate=True),
        ],
        Input("videos-preset-selector", "value"),
        State("videos-presets", "data"),
        prevent_initial_call=True,
    )
    def apply_videos_preset(selected_preset, presets):
        """Apply the selected preset's filters and page size (fires the main controller).

        Every output is an Input of the combined controller, which the
        renderer therefore runs once for the whole preset. The page size it
        writes is the selector's value, so it is persisted like a manual
        choice. A preset saved before the theme, or the search term, was stored
        leaves that control as it is.
        """
        try:
            untouched = (dash.no_update,) * 6
            if not selected_preset or not presets:
                return untouched
            preset = presets.get(selected_preset)
            if not preset:
                return untouched
            per_page = _preset_page_size(preset)
            theme = preset.get("theme")
            search = preset.get("search")
            return (
                preset.get("channel", "all"),
                theme if isinstance(theme, str) and theme else dash.no_update,
                preset.get("date", "all"),
                preset.get("sort", "date_desc"),
                search if isinstance(search, str) else dash.no_update,
                per_page if per_page is not None else dash.no_update,
            )
        except Exception as e:
            logger.error(f"Error applying videos preset: {error_text(e)}")
            return (dash.no_update,) * 6

    # The filters stay across reloads (T-138, T-174): every change is written to a cookie, which the layout reads back
    # when the tab is rendered, so the page a visitor reopens is the one they left and the request that renders the tab
    # is still the only one (T-211). A preference kept in the browser alone could only arrive after that request, and
    # repaint the page with a second.
    app.clientside_callback(
        """
        function(channel, theme, search, date, sort, perPage) {
            const filters = {channel: channel, theme: theme, search: String(search || "").slice(0, 200), date: date, sort: sort, per_page: perPage};
            const bytes = new TextEncoder().encode(JSON.stringify(filters));
            // Byte by byte: String.fromCharCode.apply would overflow on a long term.
            let binary = "";
            for (let i = 0; i < bytes.length; i++) {
                binary += String.fromCharCode(bytes[i]);
            }
            document.cookie = 'wt_videos_filters=' + btoa(binary) + '; path=/; max-age=31536000; SameSite=Lax';
            return filters;
        }
        """,
        Output(_FILTERS_STORE, "data"),
        Input("video-channel-dropdown-new", "value"),
        Input("videos-theme-dropdown", "value"),
        Input("video-search-input-new", "value"),
        Input("video-date-filter-new", "value"),
        Input("videos-sort-by", "value"),
        Input("videos-items-per-page-select", "value"),
        prevent_initial_call=True,
    )


# Nothing is loaded here: get_channels(), get_videos() and get_channel_stats() load on their first call (T-322).
