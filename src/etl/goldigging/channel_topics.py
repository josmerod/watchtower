"""Channel topics of the goldigging YouTube ETL: the one definition of what a theme is.

``channels.json``, next to this module, maps a theme key to its description and
the YouTube channels that belong to it::

    {"aa-dev": {"description": "Programming and Development", "channels": ["Fireship", ...]}}

``goldigging_youtube_posts.py`` takes every key as a topic and writes one
directory per key, ``data/youtube/<key>/youtube_videos.json``. A theme is
therefore a key of this file, whatever its prefix: ``aa-``, ``z-``, ``zz-`` and
``zzz-`` only order the keys, and a theme is a theme without them. The Videos
tab asks ``is_theme`` which directories under ``data/youtube/`` are themes and
reads each one's ``theme_description`` for its dropdown, so the tab and the ETL
cannot disagree about it.

One prefix does mean something: a key under ``aa-`` is a *main theme*
(``is_main_theme``). The ETL fetches those on every run and the others once a
day, and the Videos tab opens on them. The rule lives here for the same reason:
one definition that both read.
"""

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from src.utils.logging import get_logger

logger = get_logger(__name__)

CHANNELS_JSON = Path(__file__).with_name("channels.json")

#: The prefix of the main themes: fetched by the ETL on every run, and what the Videos tab opens on.
MAIN_THEME_PREFIX = "aa-"


def load_channel_topics() -> dict[str, Any]:
    """Read ``channels.json``: theme key -> ``{"description": str, "channels": list[str]}``.

    The file holds non-ASCII handles, so it is always read as UTF-8, never in
    the locale's encoding.

    Returns:
        The parsed mapping, in file order.

    Raises:
        OSError: The file cannot be read.
        ValueError: The file is not valid JSON.
    """
    with CHANNELS_JSON.open(encoding="utf-8") as handle:
        return json.load(handle)


@lru_cache(maxsize=1)
def _read_topics() -> dict[str, Any]:
    """``load_channel_topics()`` read once per process, or ``{}`` when the file cannot be read (one warning).

    A test that pins the loader clears this cache: every lookup below goes through it.
    """
    try:
        return load_channel_topics()
    except (OSError, ValueError) as exc:
        logger.warning("Channel topics could not be read from %s: %s", CHANNELS_JSON, exc)
        return {}


def theme_names() -> frozenset[str]:
    """The theme keys, which are the directory names the ETL writes under ``data/youtube/``.

    When the file cannot be read the result is empty and a warning is logged: a caller such as the dashboard then shows
    no themes instead of failing.

    Returns:
        Every key of ``channels.json``.
    """
    return frozenset(_read_topics())


def is_theme(name: str) -> bool:
    """Whether ``name`` is a theme: a key of ``channels.json``, so a directory the ETL writes."""
    return name in theme_names()


def is_main_theme(name: str) -> bool:
    """Whether ``name`` is a main theme: a theme whose key starts with ``MAIN_THEME_PREFIX``.

    The ETL fetches a main theme on every run and any other theme once a day; the Videos tab opens on the main themes
    alone, which is why the two read the rule from here rather than each writing its own.

    Args:
        name: A theme key.

    Returns:
        True for a listed key under the prefix, False for any other name (listed or not).
    """
    return name.startswith(MAIN_THEME_PREFIX) and is_theme(name)


def theme_description(name: str) -> str:
    """The description ``channels.json`` gives a theme, for what the Videos tab shows next to its key.

    Args:
        name: A theme key.

    Returns:
        The description without surrounding blanks, or ``""`` when ``name`` is not a theme, the file gives it none or
        the file cannot be read.
    """
    topic = _read_topics().get(name)
    description = topic.get("description") if isinstance(topic, dict) else None
    return str(description).strip() if description else ""
