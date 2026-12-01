"""Tests for the fetch cadence of the goldigging YouTube ETL (T-138, T-174).

The main themes, the keys of ``channels.json`` under ``aa-``, are fetched on every run and every other theme once per UTC day.
``data/youtube/etl_state.json`` dates, per theme, the end of its last fetch that counts; one that failed (YouTube gave
nothing for most of the theme) or that the run's budget cut short is not dated and is fetched again next cycle. A fetch YouTube
served counts even where a video is a premiere, members-only or private, or a channel is gone: those answers come back on
every run, and are told apart from a failure by what yt-dlp reports.

yt-dlp never runs here: ``get_channel_videos_by_id`` is replaced by a function that answers from a table and counts its
calls, and the tests of the levels under it hand in a fake ``YoutubeDL``. Everything is written under ``tmp_path``, which
stands in for the project root, so no test reads or writes a ``data/`` folder. The real ``channels.json`` is read where a
test says so: it is a tracked config file.

The themes are also fetched a group at a time, one process per group (T-174): ``main(topics, state_file, due_only=True)``
takes a group's themes and dates them in the group's own state file. Two such runs are started as real processes over one
temporary root, with the real file code, to show that two groups recording at the same time lose nothing.
"""

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import md5
from pathlib import Path, PurePosixPath

import pytest

import src.etl.goldigging.goldigging_youtube_posts as etl
from src.etl.goldigging import channel_topics, theme_groups
from src.services.content_search import VIDEOS_GLOB
from src.utils import snapshot_retention

REPO_ROOT = Path(etl.__file__).resolve().parents[3]

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
STAMP_NOW = "2026-11-30T12:00:00+00:00"
EARLIER_TODAY = "2026-11-30T06:00:00+00:00"
YESTERDAY = "2026-11-29T23:00:00+00:00"

# A small theme table in the shape of channels.json: two main themes, two daily ones, and one handle under two themes.
THEMES = {
    "aa-dev": {"description": "dev", "channels": ["shared", "dev-only"]},
    "aa-economics": {"description": "economics", "channels": ["eco-only"]},
    "zz-chill": {"description": "chill", "channels": ["shared", "chill-only"]},
    "zz-anime": {"description": "anime", "channels": ["anime-only"]},
}
MAIN_CHANNELS = {"shared", "dev-only", "eco-only"}
DAILY_CHANNELS = {"chill-only", "anime-only"}


class _FrozenDatetime(datetime):
    """``datetime`` as the ETL sees it in a test: its clocks read NOW."""

    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)


def _video(title: str, days: int = 1) -> dict:
    """A record with the keys the ETL writes, published ``days`` ago."""
    stamp = (NOW - timedelta(days=days)).replace(tzinfo=None).isoformat()
    return {
        "title": title,
        "url": f"https://www.youtube.com/watch?v={md5(title.encode()).hexdigest()[:11]}",
        "channel": "fixture",
        "published_at": stamp + "Z",
        "description": "",
        "views": 10,
        "length": 120,
        "thumbnail": "",
        "metadata": {"api_source": "yt_dlp", "processed_at": stamp},
    }


def _titles(project: Path, theme: str) -> list[str]:
    """The titles in a theme's file, in file order."""
    path = project / "data" / "youtube" / theme / "youtube_videos.json"
    return [video["title"] for video in json.loads(path.read_text(encoding="utf-8"))]


def _previous_fetch(project: Path, theme: str, *videos: dict) -> None:
    """What an earlier run left in a theme's directory."""
    folder = project / "data" / "youtube" / theme
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "youtube_videos.json").write_text(json.dumps(list(videos)), encoding="utf-8")


def _real_topics() -> dict:
    """The real ``channels.json``, whatever table the fixture pinned the loader to: read as the dashboard reads it, in UTF-8."""
    return json.loads(channel_topics.CHANNELS_JSON.read_text(encoding="utf-8"))


class FakeYouTube:
    """Stands in for ``get_channel_videos_by_id``: one answer per handle, and how many times each was asked.

    An answer may be a callable: it is called with the handle and the window, and what it returns is the result. A test
    uses that to change the clock mid-run.
    """

    def __init__(self, answers: dict):
        self.answers = answers
        self.downloads = Counter()
        self._lock = threading.Lock()

    def __call__(self, handle, published_after=None):
        with self._lock:
            self.downloads[handle] += 1
        answer = self.answers[handle]
        return answer(handle, published_after) if callable(answer) else answer


class FakeYoutubeDL:
    """``yt_dlp.YoutubeDL`` as the ETL uses it: a context manager whose ``extract_info`` answers by URL.

    ``errors`` maps a video id to the reason yt-dlp raises for it, as the ETL reads it when it asks for details without
    ``ignoreerrors``.
    """

    def __init__(self, listings: dict, details: dict, errors: dict | None = None):
        self.listings = listings
        self.details = details
        self.errors = errors or {}
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        self.calls.append(url)
        if url.endswith("/videos"):
            handle = url.split("/")[-2].removeprefix("@")  # the three forms the ETL tries: @handle, c/handle, channel/id
            if handle in self.listings:
                return self.listings[handle]
            raise LookupError("no such channel")  # what every URL form of an unknown channel raises
        video_id = url.split("v=")[1]
        if video_id in self.errors:
            raise etl.yt_dlp.utils.DownloadError(self.errors[video_id])
        return self.details.get(video_id)


MEMBERS_ONLY = "[youtube] bbbbbbbbbbb: Join this channel to get access to members-only content like this video, and other exclusive perks."
BOT_CHECK = "[youtube] ccccccccccc: Sign in to confirm you're not a bot. Use --cookies-from-browser or --cookies for the authentication."
AGE_GATE = "[youtube] ddddddddddd: Sign in to confirm your age. Use --cookies-from-browser or --cookies for the authentication."


def _listing(*entries: tuple, channel_id: str | None = None) -> dict:
    """A channel tab: ``(id, days ago)`` per video, or ``(id, None)`` for one whose date the listing does not give.

    ``channel_id`` is the id YouTube answers with, which the ETL reads to know two entries name one channel. A listing
    without one is a channel of its own.
    """
    listing = {"entries": [{"id": video_id, "timestamp": (NOW - timedelta(days=days)).timestamp() if days is not None else None} for video_id, days in entries]}
    if channel_id:
        listing["channel_id"] = channel_id
    return listing


def _details(video_id: str, title: str, days: int) -> dict:
    return {"id": video_id, "title": title, "webpage_url": f"https://www.youtube.com/watch?v={video_id}", "channel": "fixture", "timestamp": (NOW - timedelta(days=days)).timestamp(), "description": "", "view_count": 10, "duration": 120}


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch) -> Path:
    """A temporary project root, the small theme table in place of channels.json, and none of the ETL's caches filled."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl, "ensure_directories", lambda directories: [Path(tmp_path, directory).mkdir(parents=True, exist_ok=True) for directory in directories])
    monkeypatch.setattr(etl, "CHANNEL_TOPICS", THEMES)
    monkeypatch.setattr(channel_topics, "load_channel_topics", lambda: THEMES)
    monkeypatch.setattr(etl, "datetime", _FrozenDatetime)
    channel_topics._read_topics.cache_clear()
    etl._FETCHED.clear()
    etl._CLAIMED.clear()
    etl.CHANNEL_CACHE.clear()
    etl.VIDEO_CACHE.clear()
    yield tmp_path
    channel_topics._read_topics.cache_clear()
    etl._FETCHED.clear()
    etl._CLAIMED.clear()
    etl.CHANNEL_CACHE.clear()
    etl.VIDEO_CACHE.clear()


@pytest.fixture
def youtube(monkeypatch) -> FakeYouTube:
    """Every channel of the table answers with one video of its own, named after the handle."""
    fake = FakeYouTube({handle: etl.ChannelFetch([_video(f"{handle} one", days=index)]) for index, handle in enumerate(sorted(MAIN_CHANNELS | DAILY_CHANNELS | {"shared"}), start=1)})
    monkeypatch.setattr(etl, "get_channel_videos_by_id", fake)
    return fake


# ---------------------------------------------------------------------------
# The rule the ETL and the tab share
# ---------------------------------------------------------------------------


def test_the_main_themes_are_the_listed_keys_under_the_prefix(monkeypatch):
    topics = {"aa-dev": {"description": "d", "channels": []}, "z-sleep": {"description": "s", "channels": []}, "zz-chill": {"description": "c", "channels": []}, "aa-unlisted": {"description": "x", "channels": []}}
    listed = {key: value for key, value in topics.items() if key != "aa-unlisted"}
    with monkeypatch.context() as patch:
        patch.setattr(channel_topics, "load_channel_topics", lambda: listed)
        channel_topics._read_topics.cache_clear()
        assert [key for key in topics if channel_topics.is_main_theme(key)] == ["aa-dev"]
        assert channel_topics.is_main_theme("aa-unlisted") is False  # the prefix alone makes no theme
        assert channel_topics.is_main_theme("AA-dev") is False
    channel_topics._read_topics.cache_clear()


def test_the_real_file_has_main_themes_and_daily_ones():
    """The split the cadence and the tab's opening view are built on: some themes under ``aa-``, some under other prefixes."""
    main = sorted(theme for theme in channel_topics.theme_names() if channel_topics.is_main_theme(theme))
    daily = sorted(channel_topics.theme_names() - set(main))
    assert main and daily
    assert all(theme.startswith(channel_topics.MAIN_THEME_PREFIX) for theme in main)
    assert not any(theme.startswith(channel_topics.MAIN_THEME_PREFIX) for theme in daily)


def test_every_theme_of_the_real_file_lists_channels_and_its_ids_are_well_formed():
    # Read straight from the tracked file: the fixture of this module stands in for it everywhere else.
    topics = json.loads(channel_topics.CHANNELS_JSON.read_text(encoding="utf-8"))
    handles = [handle for topic in topics.values() for handle in topic["channels"]]
    assert handles and all(isinstance(handle, str) and handle.strip() == handle and handle for handle in handles)
    # A raw channel id is a valid entry: yt-dlp resolves it, and the ETL keeps it as the user wrote it.
    raw = [handle for handle in handles if handle.startswith("UC")]
    assert raw and all(re.fullmatch(r"UC[\w-]{22}", handle) for handle in raw), raw


def test_every_channel_of_the_real_file_is_downloaded_once_per_run(monkeypatch):
    """228 entries, 222 handles on 2026-12-01 (255 and 249 before T-247): the handles that sit under more than one theme are not downloaded twice."""
    topics = _real_topics()
    entries = sum(len(topic["channels"]) for topic in topics.values())
    handles = {handle for topic in topics.values() for handle in topic["channels"]}
    assert len(handles) < entries  # some handles sit under more than one theme, or under two spellings
    fake = FakeYouTube({handle: etl.ChannelFetch([_video(f"{handle} one")]) for handle in handles})
    monkeypatch.setattr(etl, "get_channel_videos_by_id", fake)

    for theme, topic in topics.items():
        results = etl.fetch_channels(topic["channels"])
        assert [result.videos[0]["title"] for result in results] == [f"{handle} one" for handle in topic["channels"]], theme

    assert set(fake.downloads) == handles and set(fake.downloads.values()) == {1}  # every handle once, whatever it costs


# ---------------------------------------------------------------------------
# Which themes a run fetches
# ---------------------------------------------------------------------------


def test_a_main_theme_is_fetched_on_every_run():
    state = {"aa-dev": STAMP_NOW, "aa-economics": EARLIER_TODAY}
    assert all(etl.theme_is_due(theme, state, NOW) for theme in state)


def test_a_theme_fetched_earlier_the_same_utc_day_is_left_alone():
    assert etl.theme_is_due("zz-chill", {"zz-chill": "2026-11-30T00:00:05+00:00"}, NOW) is False


def test_a_theme_last_fetched_yesterday_is_fetched_again():
    """A second before the UTC day turned is still yesterday: the theme is due first thing in the new day."""
    assert etl.theme_is_due("zz-chill", {"zz-chill": "2026-11-29T23:59:59+00:00"}, datetime(2026, 11, 30, 0, 0, tzinfo=timezone.utc)) is True


def test_the_day_is_the_utc_day_whatever_the_zone_of_the_stamp():
    cet = timezone(timedelta(hours=1))
    assert etl.theme_is_due("zz-chill", {"zz-chill": "2026-11-30T00:30:00+01:00"}, datetime(2026, 11, 29, 23, 45, tzinfo=timezone.utc)) is False  # 23:30 UTC on the 29th
    assert etl.theme_is_due("zz-chill", {"zz-chill": "2026-11-30T00:30:00+01:00"}, NOW) is True  # by 12:00 UTC it is a day old


def test_the_clock_of_the_run_is_read_in_utc():
    """01:00 in CET is midnight UTC: the day has just turned for the ETL, whatever the server's zone."""
    one_am_cet = datetime(2026, 11, 30, 1, 0, tzinfo=timezone(timedelta(hours=1)))
    assert etl.theme_is_due("zz-chill", {"zz-chill": "2026-11-29T23:30:00+00:00"}, one_am_cet) is True


@pytest.mark.parametrize("state", [{}, {"zz-chill": "not a date"}, {"zz-chill": ""}, {"zz-anime": STAMP_NOW}], ids=["never-fetched", "unreadable-stamp", "blank-stamp", "dated-under-another-name"])
def test_a_theme_the_state_does_not_date_is_fetched(state):
    assert etl.theme_is_due("zz-chill", state, NOW) is True


def test_a_stamp_without_a_zone_is_read_as_utc():
    assert etl.theme_is_due("zz-chill", {"zz-chill": "2026-11-30T06:00:00"}, NOW) is False


def test_recording_a_fetch_dates_the_theme_and_leaves_the_state_it_was_given():
    before = {"zz-anime": YESTERDAY}
    after = etl.record_fetch(before, "zz-anime", NOW)
    assert before == {"zz-anime": YESTERDAY}
    assert after == {"zz-anime": STAMP_NOW}


def test_recording_a_fetch_writes_the_moment_in_utc():
    one_am_cet = datetime(2026, 11, 30, 1, 0, tzinfo=timezone(timedelta(hours=1)))
    assert etl.record_fetch({}, "zz-anime", one_am_cet) == {"zz-anime": "2026-11-30T00:00:00+00:00"}


def test_the_main_themes_go_first_and_the_others_longest_waiting_first():
    """The budget is a ceiling and cuts the tail of a run: the tail is the themes fetched most recently, never always the same ones."""
    themes = ["zz-chill", "aa-economics", "zz-anime", "aa-dev", "zz-cooking"]
    state = {"zz-chill": "2026-11-29T10:00:00+00:00", "zz-anime": "2026-11-29T22:00:00+00:00", "aa-economics": STAMP_NOW, "aa-dev": STAMP_NOW}

    assert etl.run_order(themes, state) == ["aa-economics", "aa-dev", "zz-cooking", "zz-chill", "zz-anime"]  # zz-cooking was never fetched: it waits longest


def test_without_a_state_the_run_follows_the_file():
    assert etl.run_order(list(THEMES), {}) == list(THEMES) == ["aa-dev", "aa-economics", "zz-chill", "zz-anime"]


def test_a_theme_the_state_dates_with_something_unreadable_waits_like_one_never_fetched():
    assert etl.run_order(["zz-chill", "zz-anime"], {"zz-chill": "later", "zz-anime": "yesterday"}) == ["zz-chill", "zz-anime"]  # both unreadable: file order
    assert etl.run_order(["zz-chill", "zz-anime"], {"zz-chill": "not a date", "zz-anime": STAMP_NOW}) == ["zz-chill", "zz-anime"]


# ---------------------------------------------------------------------------
# The state file
# ---------------------------------------------------------------------------


def test_the_state_file_sits_with_the_output_survives_retention_and_is_no_channel(project):
    path = etl.fetch_state_path()
    assert path == project / "data" / "youtube" / "etl_state.json"
    # The search reads youtube/*/youtube_videos.json and the tab every directory with that file: the state is neither.
    assert PurePosixPath("youtube/aa-dev/youtube_videos.json").match(VIDEOS_GLOB)
    assert not PurePosixPath("youtube/etl_state.json").match(VIDEOS_GLOB)

    path.parent.mkdir(parents=True)
    path.write_text("{}", encoding="utf-8")
    older = path.parent / "aa-dev_20260101_000000.json"
    older.write_text("x", encoding="utf-8")
    (path.parent / "aa-dev_20260102_000000.json").write_text("x", encoding="utf-8")

    marked = {action.path for action in snapshot_retention.plan_prune(project / "data", keep_last=1)}
    report = snapshot_retention.run_retention(project / "data", keep_last=1, dry_run=True)

    assert marked == {older}  # a prune keeps the newest snapshot and takes the older one...
    assert report.skipped_unparseable == 0  # ...and the state is neither pruned nor flagged as a stray: it is protected by name


def test_a_missing_state_file_dates_nothing(tmp_path):
    assert etl.read_fetch_state(tmp_path / "etl_state.json") == {}


@pytest.mark.parametrize(
    "text",
    ["{not json", "", '["zz-chill"]', '{"themes": ["zz-chill"]}', '{"themes": {"zz-chill": 20261130}}', "null"],
    ids=["malformed", "empty", "a-list", "themes-not-a-mapping", "stamp-not-a-string", "json-null"],
)
def test_a_damaged_state_file_dates_nothing(tmp_path, caplog, text):
    """One more fetch, never one fewer: a file that cannot be trusted is the same as no file."""
    path = tmp_path / "etl_state.json"
    path.write_text(text, encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        assert etl.read_fetch_state(path) == {}
    assert ("No se pudo leer el estado" in caplog.text) is (text in ("{not json", ""))  # said when the text is not JSON; a wrong shape needs no warning


def test_an_unreadable_state_file_dates_nothing_and_says_why(tmp_path, monkeypatch, caplog):
    def refuse(self, *args, **kwargs):
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "read_text", refuse)
    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        assert etl.read_fetch_state(tmp_path / "etl_state.json") == {}
    assert "No se pudo leer el estado de descargas" in caplog.text and "locked" in caplog.text


def test_the_state_round_trips_and_leaves_no_temporary_file(tmp_path):
    path = tmp_path / "youtube" / "etl_state.json"
    state = etl.record_fetch({"zz-anime": YESTERDAY}, "aa-dev", NOW)

    etl.write_fetch_state(path, state)

    assert etl.read_fetch_state(path) == state == {"zz-anime": YESTERDAY, "aa-dev": STAMP_NOW}
    assert json.loads(path.read_text(encoding="utf-8")) == {"themes": {"aa-dev": STAMP_NOW, "zz-anime": YESTERDAY}}
    assert [entry.name for entry in path.parent.iterdir()] == ["etl_state.json"]


def test_a_write_that_fails_leaves_the_previous_state_whole(tmp_path, monkeypatch):
    path = tmp_path / "etl_state.json"
    etl.write_fetch_state(path, {"zz-anime": YESTERDAY})

    def die(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", die)
    with pytest.raises(OSError, match="disk full"):
        etl.write_fetch_state(path, {"zz-anime": STAMP_NOW})

    assert etl.read_fetch_state(path) == {"zz-anime": YESTERDAY}
    assert [entry.name for entry in path.parent.iterdir()] == ["etl_state.json"]


# ---------------------------------------------------------------------------
# One channel, once per run, filed under each of its themes
# ---------------------------------------------------------------------------


def test_a_channel_listed_under_two_themes_is_downloaded_once_and_filed_under_both(project, youtube):
    assert etl.process_topic("aa-dev", THEMES["aa-dev"]["channels"]) is True
    assert etl.process_topic("zz-chill", THEMES["zz-chill"]["channels"]) is True

    assert youtube.downloads == Counter({handle: 1 for handle in ("shared", "dev-only", "chill-only")})
    assert _titles(project, "aa-dev") == ["dev-only one", "shared one"]  # newest first: shared one is the oldest video of the fixture
    assert _titles(project, "zz-chill") == ["chill-only one", "shared one"]  # the same channel, filed under its second theme
    for theme in ("aa-dev", "zz-chill"):
        assert (project / "data" / "youtube" / theme / "youtube_videos.csv").is_file()


def test_a_theme_file_keeps_the_record_the_etl_writes(project, youtube):
    etl.process_topic("aa-dev", THEMES["aa-dev"]["channels"])
    (first, *_) = json.loads((project / "data" / "youtube" / "aa-dev" / "youtube_videos.json").read_text(encoding="utf-8"))
    assert sorted(first) == sorted(_video("x"))  # same keys as the ETL's record: title, url, channel, published_at, ...
    assert first["url"].startswith("https://www.youtube.com/watch?v=") and first["published_at"].endswith("Z")


def test_a_handle_listed_twice_in_one_theme_is_one_channel(project, monkeypatch):
    fake = FakeYouTube({"dup": etl.ChannelFetch([_video("dup one")])})
    monkeypatch.setattr(etl, "get_channel_videos_by_id", fake)

    assert etl.process_topic("aa-dev", ["dup", "dup", "dup"]) is True

    assert fake.downloads == {"dup": 1} and _titles(project, "aa-dev") == ["dup one"]


def test_a_theme_file_holds_once_a_channel_listed_by_handle_and_by_raw_id(project, monkeypatch):
    """Two spellings of one channel in a theme used to put every video of the channel in its file twice."""
    listing = _listing(("aaaaaaaaaaa", 1), ("bbbbbbbbbbb", 2), channel_id=RAW_ID)
    ydl = FakeYoutubeDL(listings={"mugiwave": listing, RAW_ID: listing}, details={"aaaaaaaaaaa": _details("aaaaaaaaaaa", "first", 1), "bbbbbbbbbbb": _details("bbbbbbbbbbb", "second", 2)})
    monkeypatch.setattr(etl.yt_dlp, "YoutubeDL", lambda opts: ydl)

    assert etl.process_topic("aa-dev", ["mugiwave", RAW_ID]) is True

    assert _titles(project, "aa-dev") == ["first", "second"]  # newest first, each once
    assert len([url for url in ydl.calls if "watch?v=" in url]) == 2


# ---------------------------------------------------------------------------
# Complete or not: only a fetch YouTube served most of dates a theme
# ---------------------------------------------------------------------------


def test_a_channel_that_is_gone_does_not_keep_the_theme_from_counting_as_fetched(project, monkeypatch, caplog):
    """One channel of two without a listing is a handle that no longer exists, not an outage: the theme counts, and what the other channels gave is written."""
    monkeypatch.setattr(etl, "get_channel_videos_by_id", FakeYouTube({"shared": etl.ChannelFetch([], resolved=False), "dev-only": etl.ChannelFetch([_video("dev one")])}))
    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        assert etl.process_topic("aa-dev", THEMES["aa-dev"]["channels"]) is True
    assert _titles(project, "aa-dev") == ["dev one"]
    assert "sin respuesta de 1 canal(es) ['shared']" in caplog.text  # said all the same


def test_a_video_youtube_will_not_serve_does_not_keep_the_theme_from_counting_as_fetched(project, monkeypatch, caplog):
    """A premiere that is not live yet, a members-only video: no details today and none in two hours either. The theme counts."""
    monkeypatch.setattr(etl, "get_channel_videos_by_id", FakeYouTube({"shared": etl.ChannelFetch([_video("shared one")], unavailable=("bbbbbbbbbbb",)), "dev-only": etl.ChannelFetch([_video("dev one")])}))
    with caplog.at_level(logging.INFO, logger=etl.logger.name):
        assert etl.process_topic("aa-dev", THEMES["aa-dev"]["channels"]) is True
    assert _titles(project, "aa-dev") == ["shared one", "dev one"]
    assert "1 vídeo(s) que YouTube no sirve a todos (solo miembros, estreno, privado o con restricción de edad): {'shared': ('bbbbbbbbbbb',)}" in caplog.text
    assert "no cuenta como descargado" not in caplog.text  # said at INFO: nothing went wrong


def test_a_theme_with_more_members_only_videos_than_a_quarter_still_counts(project, monkeypatch):
    """Measured on 2026-11-30: aa-economics, 70 of its videos members-only out of 239. Counted as missing, the theme would never be fetched for the day."""
    monkeypatch.setattr(etl, "get_channel_videos_by_id", FakeYouTube({"eco-only": etl.ChannelFetch([_video("eco one")], unavailable=("a" * 11, "b" * 11, "c" * 11, "d" * 11), fetched=1)}))

    assert etl.process_topic("aa-economics", THEMES["aa-economics"]["channels"]) is True
    assert _titles(project, "aa-economics") == ["eco one"]


def test_a_channel_whose_new_videos_are_all_age_restricted_does_not_fail_its_theme(project, monkeypatch, caplog):
    """Measured on 2026-11-30 (zz-anime, one channel): the two videos of the window ask for a sign-in to confirm the age. The ETL signs in to nothing, so that is YouTube's answer, and a fetch that loses nothing counts."""
    monkeypatch.setattr(etl, "get_channel_videos_by_id", FakeYouTube({handle: etl.ChannelFetch([], unavailable=("a" * 11, "b" * 11), fetched=48) for handle in THEMES["zz-anime"]["channels"][:1]}))
    with caplog.at_level(logging.INFO, logger=etl.logger.name):
        assert etl.process_topic("zz-anime", THEMES["zz-anime"]["channels"][:1]) is True
    assert not (project / "data" / "youtube" / "zz-anime" / "youtube_videos.json").exists()  # nothing new in the window: nothing written
    assert "con restricción de edad)" in caplog.text and "no cuenta como descargado" not in caplog.text


def test_videos_whose_fetch_failed_count_against_the_theme(project, monkeypatch, caplog):
    """A bot check, a rate limit, a timeout: YouTube answered nothing. More than a quarter of the videos lost is a fetch that does not count and writes nothing."""
    _previous_fetch(project, "aa-dev", _video("whole one", days=3))
    monkeypatch.setattr(etl, "get_channel_videos_by_id", FakeYouTube({"shared": etl.ChannelFetch([_video("shared one")], missing=("bbbbbbbbbbb",), fetched=1), "dev-only": etl.ChannelFetch([_video("dev one")], fetched=1)}))
    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        assert etl.process_topic("aa-dev", THEMES["aa-dev"]["channels"]) is False
    assert _titles(project, "aa-dev") == ["whole one"]  # the previous file stays
    assert "sin detalles de 1 vídeo(s) {'shared': ('bbbbbbbbbbb',)}" in caplog.text
    assert "vídeos sin detalles 1 de 3), no cuenta como descargado" in caplog.text


def test_a_fetch_that_failed_writes_nothing_where_there_was_no_file(project, monkeypatch):
    monkeypatch.setattr(etl, "get_channel_videos_by_id", FakeYouTube({handle: etl.ChannelFetch([], resolved=False) for handle in ("shared", "dev-only")}))

    assert etl.process_topic("aa-dev", THEMES["aa-dev"]["channels"]) is False
    assert not (project / "data" / "youtube" / "aa-dev" / "youtube_videos.json").exists()


@pytest.mark.parametrize(
    "channels,unanswered,fetched,missing",
    [(2, 1, 4, 0), (2, 0, 3, 1), (10, 5, 100, 25), (1, 0, 0, 0), (0, 0, 0, 0)],
    ids=["half-the-channels", "a-quarter-of-the-videos", "both-at-the-line", "nothing-listed", "no-channel"],
)
def test_what_a_fetch_may_miss_and_still_count(channels, unanswered, fetched, missing):
    assert etl.fetch_failed(channels, unanswered, fetched, missing) is False


@pytest.mark.parametrize(
    "channels,unanswered,fetched,missing",
    [(2, 2, 0, 0), (3, 2, 0, 0), (1, 1, 0, 0), (2, 0, 3, 2), (1, 0, 0, 1), (10, 1, 0, 50)],
    ids=["every-channel", "two-of-three-channels", "the-only-channel", "two-fifths-of-the-videos", "the-only-video", "a-channel-whose-every-video-failed"],
)
def test_what_makes_a_fetch_count_as_failed(channels, unanswered, fetched, missing):
    assert etl.fetch_failed(channels, unanswered, fetched, missing) is True


def test_a_theme_youtube_mostly_ignored_keeps_the_previous_file_and_is_fetched_again(project, monkeypatch, caplog):
    """Two channels of three silent: a file with a third of the videos is worse than the previous one, which stays until the theme is fetched whole."""
    _previous_fetch(project, "zz-anime", _video("whole one", days=3), _video("whole two", days=4), _video("whole three", days=5))
    answers = {"anime-one": etl.ChannelFetch([_video("anime one")], fetched=1), "anime-two": etl.ChannelFetch([], resolved=False), "anime-three": etl.ChannelFetch([], resolved=False)}
    monkeypatch.setattr(etl, "get_channel_videos_by_id", FakeYouTube(answers))
    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        assert etl.process_topic("zz-anime", list(answers)) is False
    assert _titles(project, "zz-anime") == ["whole one", "whole two", "whole three"]
    assert "Tema zz-anime: YouTube no respondió por la mayor parte del tema (canales sin respuesta 2 de 3; vídeos sin detalles 0 de 1), no cuenta como descargado y se conserva el fichero anterior" in caplog.text


def test_a_theme_whose_channels_answered_with_nothing_new_is_complete_and_keeps_its_file(project, monkeypatch):
    """No video in the window is an answer, not a failure: the file of the previous fetch stays, as it always did."""
    _previous_fetch(project, "aa-dev", _video("old one", days=90))
    monkeypatch.setattr(etl, "get_channel_videos_by_id", FakeYouTube({handle: etl.ChannelFetch([]) for handle in ("shared", "dev-only")}))

    assert etl.process_topic("aa-dev", THEMES["aa-dev"]["channels"]) is True
    assert _titles(project, "aa-dev") == ["old one"]


def test_a_theme_no_channel_of_which_answered_is_not_complete_and_writes_nothing(project, monkeypatch):
    _previous_fetch(project, "aa-dev", _video("old one", days=90))
    monkeypatch.setattr(etl, "get_channel_videos_by_id", FakeYouTube({handle: etl.ChannelFetch([], resolved=False) for handle in ("shared", "dev-only")}))

    assert etl.process_topic("aa-dev", THEMES["aa-dev"]["channels"]) is False
    assert _titles(project, "aa-dev") == ["old one"]


def test_a_theme_the_deadline_cut_short_writes_nothing_and_is_not_complete(project, monkeypatch):
    """Half a theme is worse than yesterday's whole one: the file stays as it was until the theme is fetched whole."""
    _previous_fetch(project, "aa-dev", _video("old one", days=3))
    monkeypatch.setattr(etl, "get_channel_videos_by_id", FakeYouTube({"shared": etl.ChannelFetch([], cut=True), "dev-only": etl.ChannelFetch([_video("dev one")])}))

    assert etl.process_topic("aa-dev", THEMES["aa-dev"]["channels"]) is False
    assert _titles(project, "aa-dev") == ["old one"]


def test_a_channel_that_makes_the_fetch_raise_is_no_answer(project, monkeypatch):
    def explode(handle, ydl):
        raise RuntimeError("yt-dlp blew up")

    monkeypatch.setattr(etl, "get_cached_channel_info", explode)
    result = etl.get_channel_videos_by_id("anyone")
    assert result == etl.ChannelFetch([], resolved=False)


def test_a_fetch_that_raises_in_its_thread_is_no_answer_either(monkeypatch):
    def explode(handle, published_after=None):
        raise RuntimeError("outside yt-dlp")

    monkeypatch.setattr(etl, "get_channel_videos_by_id", explode)
    assert etl.fetch_channels(["anyone"]) == [etl.ChannelFetch([], resolved=False)]


# ---------------------------------------------------------------------------
# What one channel and one video give, without yt-dlp
# ---------------------------------------------------------------------------


def test_a_channel_youtube_does_not_know_is_not_resolved(monkeypatch, caplog):
    ydl = FakeYoutubeDL(listings={}, details={})
    monkeypatch.setattr(etl.yt_dlp, "YoutubeDL", lambda opts: ydl)
    with caplog.at_level(logging.ERROR, logger=etl.logger.name):
        result = etl.get_channel_videos_by_id("nobody", published_after="2000-01-01T00:00:00")

    assert result == etl.ChannelFetch([], resolved=False)
    assert len(ydl.calls) == 3 and "No se pudo encontrar el canal: nobody" in caplog.text  # the three URL forms the ETL tries


def test_a_video_youtube_gives_no_details_for_is_reported_and_left_out(monkeypatch):
    ydl = FakeYoutubeDL(
        listings={"chan": _listing(("aaaaaaaaaaa", 1), ("bbbbbbbbbbb", 2), ("ccccccccccc", 3))},
        details={"aaaaaaaaaaa": _details("aaaaaaaaaaa", "first", 1), "ccccccccccc": _details("ccccccccccc", "third", 3)},
    )
    monkeypatch.setattr(etl.yt_dlp, "YoutubeDL", lambda opts: ydl)

    result = etl.get_channel_videos_by_id("chan", published_after="2000-01-01T00:00:00")

    assert result.resolved and not result.cut
    assert result.fetched == 2  # both videos whose details came, counted before the window filter
    assert sorted(video["title"] for video in result.videos) == ["first", "third"]  # two workers: order is whatever finished first
    assert sorted(result.missing) == ["bbbbbbbbbbb"] and result.unavailable == ()  # nothing came and nothing was said: a failure


def test_what_youtube_will_not_serve_is_told_apart_from_what_failed_to_come(monkeypatch):
    """The ETL asks for the details without ``ignoreerrors``, so that yt-dlp raises with the reason; the reason says which kind it is."""
    ydl = FakeYoutubeDL(
        listings={"chan": _listing(("aaaaaaaaaaa", 1), ("bbbbbbbbbbb", 2), ("ccccccccccc", 3))},
        details={"aaaaaaaaaaa": _details("aaaaaaaaaaa", "first", 1)},
        errors={"bbbbbbbbbbb": MEMBERS_ONLY, "ccccccccccc": BOT_CHECK},
    )
    monkeypatch.setattr(etl.yt_dlp, "YoutubeDL", lambda opts: ydl)

    result = etl.get_channel_videos_by_id("chan", published_after="2000-01-01T00:00:00")

    assert [video["title"] for video in result.videos] == ["first"] and result.fetched == 1
    assert result.unavailable == ("bbbbbbbbbbb",) and result.missing == ("ccccccccccc",)


@pytest.mark.parametrize(
    "error,unavailable",
    [
        (MEMBERS_ONLY, True),
        ("[youtube] bbbbbbbbbbb: This video is available to this channel's members on level: Premium Member (or any higher level). Join this channel to get access to members-only content and other exclusive perks.", True),
        ("[youtube] bbbbbbbbbbb: Premieres in 5 hours", True),
        ("[youtube] bbbbbbbbbbb: Private video. Sign in if you've been granted access to this video", True),
        (AGE_GATE, True),  # never served to a client that signs in to nothing: an answer, not a failed fetch
        (BOT_CHECK, False),
        ("[youtube] bbbbbbbbbbb: HTTP Error 429: Too Many Requests", False),
        ("ERROR: Unable to download webpage: The read operation timed out", False),
        ("", False),
        ("[youtube] bbbbbbbbbbb: Video unavailable", False),  # not in the list: nothing is assumed of a message the ETL does not know
    ],
    ids=["members-only", "member-level", "premiere", "private", "age-gate", "bot-check", "rate-limit", "timeout", "empty", "unknown"],
)
def test_what_yt_dlp_reports_for_a_video_it_gives_no_details_of(error, unavailable):
    assert etl.youtube_wont_serve(error) is unavailable


def test_videos_outside_the_window_are_left_out(monkeypatch):
    """Older than the window in the listing: never fetched, and the listing is not read past it. Older in its details than the listing could tell: dropped."""
    window_start = (NOW - timedelta(days=42)).replace(tzinfo=None).isoformat()
    ydl = FakeYoutubeDL(
        listings={"chan": _listing(("aaaaaaaaaaa", 1), ("olddetails", None), ("oldlisting1", 400), ("neverreache", 2))},
        details={"aaaaaaaaaaa": _details("aaaaaaaaaaa", "in", 1), "olddetails": _details("olddetails", "out", 400)},
    )
    monkeypatch.setattr(etl.yt_dlp, "YoutubeDL", lambda opts: ydl)

    result = etl.get_channel_videos_by_id("chan", published_after=window_start)

    assert [video["title"] for video in result.videos] == ["in"] and result.missing == ()
    assert not any("neverreache" in url for url in ydl.calls)


def test_a_video_batch_the_deadline_ends_is_reported_as_cut(monkeypatch):
    monkeypatch.setattr(etl, "get_cached_video_info", lambda video_id, ydl: _details(video_id, video_id, 1))
    monkeypatch.setattr(etl, "_RUN_START", time.monotonic() - etl.RUN_DEADLINE_SECONDS - 1)

    videos, missing, unavailable, cut = etl.process_video_batch(["aaaaaaaaaaa", "bbbbbbbbbbb"], FakeYoutubeDL({}, {}))

    assert videos == [] and missing == [] and unavailable == [] and cut is True  # whatever was fetched is dropped: the run is over


def test_a_video_batch_that_runs_to_the_end_is_not_cut(monkeypatch):
    monkeypatch.setattr(etl, "get_cached_video_info", lambda video_id, ydl: _details(video_id, video_id, 1))
    monkeypatch.setattr(etl, "_RUN_START", time.monotonic())

    videos, missing, unavailable, cut = etl.process_video_batch(["aaaaaaaaaaa", "bbbbbbbbbbb"], FakeYoutubeDL({}, {}))

    assert sorted(video["title"] for video in videos) == ["aaaaaaaaaaa", "bbbbbbbbbbb"] and missing == [] and unavailable == [] and cut is False


def test_the_details_are_asked_for_without_ignoreerrors_and_the_listing_with_it(monkeypatch):
    """A listing that fails must stay a silent ``None`` (the channel is unanswered); a detail that fails must raise, so that the reason is read."""
    seen = []

    class OptsYoutubeDL(FakeYoutubeDL):
        def __enter__(self):
            seen.append(self.opts)
            return self

    def make(opts):
        ydl = OptsYoutubeDL(listings={"chan": _listing(("aaaaaaaaaaa", 1))}, details={"aaaaaaaaaaa": _details("aaaaaaaaaaa", "first", 1)})
        ydl.opts = opts
        return ydl

    monkeypatch.setattr(etl.yt_dlp, "YoutubeDL", make)
    etl.get_channel_videos_by_id("chan", published_after="2000-01-01T00:00:00")

    assert [opts["ignoreerrors"] for opts in seen] == [True, False]
    assert all(opts["quiet"] and opts["no_warnings"] and opts["socket_timeout"] == 30 for opts in seen)  # the rest of the client is the same


def test_a_detail_fetch_that_raises_something_else_is_a_failure(monkeypatch):
    """Only yt-dlp's own error carries a reason; anything else is a fetch that gave nothing."""

    def blow_up(video_id, ydl):
        raise ConnectionError("the socket closed")

    monkeypatch.setattr(etl, "get_cached_video_info", blow_up)
    videos, missing, unavailable, cut = etl.process_video_batch(["aaaaaaaaaaa"], FakeYoutubeDL({}, {}))

    assert (videos, unavailable, cut) == ([], [], False) and missing == ["aaaaaaaaaaa"]


def test_a_listing_without_a_channel_id_claims_nothing(monkeypatch):
    ydl = FakeYoutubeDL(listings={"one": _listing(("aaaaaaaaaaa", 1)), "two": _listing(("bbbbbbbbbbb", 1))}, details={"aaaaaaaaaaa": _details("aaaaaaaaaaa", "one's", 1), "bbbbbbbbbbb": _details("bbbbbbbbbbb", "two's", 1)})
    monkeypatch.setattr(etl.yt_dlp, "YoutubeDL", lambda opts: ydl)

    results = etl.fetch_channels(["one", "two"])

    assert [result.alias_of for result in results] == [None, None]
    assert [[video["title"] for video in result.videos] for result in results] == [["one's"], ["two's"]]


RAW_ID = "UCmlC4U-_00j40kDagJZwwXQ"  # what YouTube answers for the handle mugiwave: channels.json lists both spellings in one theme


def test_a_channel_listed_by_handle_and_by_raw_id_is_downloaded_once_and_filed_twice(monkeypatch):
    """channels.json lists mugiwave and its raw channel id in one theme. YouTube answers both with the same channel id: one download, both entries hold its videos."""
    listing = _listing(("aaaaaaaaaaa", 1), ("bbbbbbbbbbb", 2), channel_id=RAW_ID)
    ydl = FakeYoutubeDL(listings={"mugiwave": listing, RAW_ID: listing}, details={"aaaaaaaaaaa": _details("aaaaaaaaaaa", "first", 1), "bbbbbbbbbbb": _details("bbbbbbbbbbb", "second", 2)})
    monkeypatch.setattr(etl.yt_dlp, "YoutubeDL", lambda opts: ydl)

    results = etl.fetch_channels(["mugiwave", RAW_ID])

    # Both entries are fetched at once: whichever resolves first is the one this run downloads under (three workers, no order).
    owner, alias = sorted(results, key=lambda result: result.alias_of is None, reverse=True)
    assert owner.alias_of is None and alias.alias_of in ("mugiwave", RAW_ID)
    assert alias.videos == owner.videos and len(owner.videos) == 2
    detail_calls = [url for url in ydl.calls if "watch?v=" in url]
    assert sorted(detail_calls) == ["https://www.youtube.com/watch?v=aaaaaaaaaaa", "https://www.youtube.com/watch?v=bbbbbbbbbbb"]  # each video once
    assert len([url for url in ydl.calls if url.endswith("/videos")]) == 2  # both entries resolve their listing: that is how the id is known
    assert etl._CLAIMED == {RAW_ID: alias.alias_of}  # the channel is claimed under the entry that fetched it, once


def test_the_entry_that_resolved_earlier_in_the_run_keeps_the_channel(monkeypatch):
    """The claim lasts the whole run: in a later theme, the entry listed first takes the result of the one that already fetched."""
    listing = _listing(("aaaaaaaaaaa", 1), channel_id=RAW_ID)
    ydl = FakeYoutubeDL(listings={RAW_ID: listing, "mugiwave": listing}, details={"aaaaaaaaaaa": _details("aaaaaaaaaaa", "first", 1)})
    monkeypatch.setattr(etl.yt_dlp, "YoutubeDL", lambda opts: ydl)

    first = etl.fetch_channels([RAW_ID])
    second = etl.fetch_channels(["mugiwave"])

    assert first[0].alias_of is None and second[0].alias_of == RAW_ID
    assert second[0].videos == first[0].videos and len([url for url in ydl.calls if "watch?v=" in url]) == 1


def test_an_alias_of_a_channel_the_deadline_took_is_cut_like_it(monkeypatch):
    monkeypatch.setattr(etl, "get_channel_videos_by_id", lambda handle, published_after=None: etl.ChannelFetch([], alias_of="mugiwave"))
    etl._FETCHED["mugiwave"] = etl.ChannelFetch([], cut=True)

    assert etl.fetch_channels([RAW_ID]) == [etl.ChannelFetch([], cut=True, alias_of="mugiwave")]


def test_a_raw_channel_id_tries_the_form_that_can_answer_it_first(monkeypatch):
    ydl = FakeYoutubeDL(listings={RAW_ID: _listing(("aaaaaaaaaaa", 1))}, details={"aaaaaaaaaaa": _details("aaaaaaaaaaa", "first", 1)})
    monkeypatch.setattr(etl.yt_dlp, "YoutubeDL", lambda opts: ydl)

    result = etl.get_channel_videos_by_id(RAW_ID, published_after="2000-01-01T00:00:00")

    assert ydl.calls[0] == f"https://www.youtube.com/channel/{RAW_ID}/videos" and [video["title"] for video in result.videos] == ["first"]
    assert len([url for url in ydl.calls if url.endswith("/videos")]) == 1


def test_channels_the_deadline_kept_from_finishing_are_cut(monkeypatch):
    monkeypatch.setattr(etl, "get_channel_videos_by_id", lambda handle, published_after=None: etl.ChannelFetch([_video("late one")]))
    monkeypatch.setattr(etl, "_RUN_START", time.monotonic() - etl.RUN_DEADLINE_SECONDS - 1)

    assert etl.fetch_channels(["late-one", "late-two"]) == [etl.ChannelFetch([], cut=True)] * 2


# ---------------------------------------------------------------------------
# A run: which themes it fetches, and what it dates
# ---------------------------------------------------------------------------


def _state(project: Path) -> dict:
    return etl.read_fetch_state(etl.fetch_state_path())


def _seed(project: Path, state: dict) -> None:
    etl.write_fetch_state(etl.fetch_state_path(), state)


def test_without_a_state_file_every_theme_is_fetched_once(project, youtube):
    """The first run after a deploy."""
    etl.main()

    assert youtube.downloads == Counter({handle: 1 for handle in MAIN_CHANNELS | DAILY_CHANNELS})
    assert _state(project) == {theme: STAMP_NOW for theme in THEMES}


def test_a_run_after_the_daily_fetch_of_the_day_touches_only_the_main_themes(project, youtube):
    _seed(project, {theme: EARLIER_TODAY for theme in THEMES})
    for theme in ("zz-chill", "zz-anime"):
        _previous_fetch(project, theme, _video(f"{theme} from yesterday", days=2))

    etl.main()

    assert youtube.downloads == Counter({handle: 1 for handle in MAIN_CHANNELS})
    assert _titles(project, "zz-chill") == ["zz-chill from yesterday"] and _titles(project, "zz-anime") == ["zz-anime from yesterday"]  # skipped themes keep their records
    assert _state(project) == {**{theme: EARLIER_TODAY for theme in THEMES}, "aa-dev": STAMP_NOW, "aa-economics": STAMP_NOW}


def test_a_day_later_the_daily_themes_are_fetched_again(project, youtube):
    _seed(project, {theme: EARLIER_TODAY for theme in ("aa-dev", "aa-economics")} | {theme: YESTERDAY for theme in ("zz-chill", "zz-anime")})

    etl.main()

    assert youtube.downloads == Counter({handle: 1 for handle in MAIN_CHANNELS | DAILY_CHANNELS})
    assert _state(project) == {theme: STAMP_NOW for theme in THEMES}


def test_a_theme_youtube_stays_silent_for_is_not_dated_and_the_next_cycle_fetches_it_again(project, monkeypatch, caplog):
    """Every channel without a listing, as when YouTube blocks the run: the theme does not count, and the next cycle tries again."""
    monkeypatch.setattr(etl, "CHANNEL_TOPICS", {**THEMES, "zz-anime": {"description": "anime", "channels": ["anime-only", "anime-two"]}})
    _seed(project, {**{theme: EARLIER_TODAY for theme in THEMES}, "zz-anime": YESTERDAY})
    answers = {handle: etl.ChannelFetch([_video(f"{handle} one")]) for handle in MAIN_CHANNELS | DAILY_CHANNELS | {"anime-two"}}
    answers["anime-only"] = etl.ChannelFetch([], resolved=False)
    answers["anime-two"] = etl.ChannelFetch([], resolved=False)
    fake = FakeYouTube(answers)
    monkeypatch.setattr(etl, "get_channel_videos_by_id", fake)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        etl.main()

    assert _state(project) == {theme: STAMP_NOW for theme in ("aa-dev", "aa-economics")} | {"zz-chill": EARLIER_TODAY, "zz-anime": YESTERDAY}  # not dated: still yesterday's
    assert not (project / "data" / "youtube" / "zz-anime" / "youtube_videos.json").exists()  # nothing to write (the directory is made before the fetch)
    assert "no cuenta como descargado" in caplog.text and "la descarga no está completa" in caplog.text

    fake.downloads.clear()
    answers["anime-only"] = etl.ChannelFetch([_video("anime-only one")], fetched=1)
    # Three served, one YouTube will not serve (a premiere, members-only): an answer, the theme counts
    answers["anime-two"] = etl.ChannelFetch([_video(f"anime-two {n}", days=n) for n in (1, 2, 3)], unavailable=("bbbbbbbbbbb",), fetched=3)
    etl.main()

    assert fake.downloads == Counter({handle: 1 for handle in MAIN_CHANNELS | {"anime-only", "anime-two"}})
    assert _titles(project, "zz-anime") == ["anime-only one", "anime-two 1", "anime-two 2", "anime-two 3"]  # newest first; a tie keeps the channel order
    assert _state(project)["zz-anime"] == STAMP_NOW


def test_the_state_is_written_theme_by_theme_so_a_crash_keeps_what_was_done(project, youtube, monkeypatch, caplog):
    real = etl.process_topic

    def crash_on_the_third(theme, channels, published_after=None):
        if theme == "zz-chill":
            raise RuntimeError("the disk went away")
        return real(theme, channels, published_after)

    monkeypatch.setattr(etl, "process_topic", crash_on_the_third)
    with caplog.at_level(logging.ERROR, logger=etl.logger.name):
        etl.main()

    assert _state(project) == {theme: STAMP_NOW for theme in ("aa-dev", "aa-economics")}  # the two themes before the crash
    assert "Error en el proceso ETL de YouTube" in caplog.text


def test_a_state_file_that_cannot_be_written_does_not_stop_the_run(project, youtube, monkeypatch, caplog):
    def refuse(path, state):
        raise OSError("read-only file system")

    monkeypatch.setattr(etl, "write_fetch_state", refuse)
    with caplog.at_level(logging.ERROR, logger=etl.logger.name):
        etl.main()

    assert youtube.downloads == Counter({handle: 1 for handle in MAIN_CHANNELS | DAILY_CHANNELS})  # every theme was still written
    assert not etl.fetch_state_path().exists() and "No se pudo escribir el estado de descargas" in caplog.text


def test_a_theme_named_on_the_command_line_is_fetched_whatever_the_state_says(project, youtube):
    _seed(project, {theme: EARLIER_TODAY for theme in THEMES})

    etl.main(["zz-anime"])

    assert youtube.downloads == {"anime-only": 1}
    assert _state(project) == {**{theme: EARLIER_TODAY for theme in THEMES}, "zz-anime": STAMP_NOW}


def test_an_unknown_theme_named_on_the_command_line_fetches_nothing(project, monkeypatch, caplog):
    fake = FakeYouTube({})
    monkeypatch.setattr(etl, "get_channel_videos_by_id", fake)
    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        etl.main(["zz-nowhere"])
    assert fake.downloads == {} and "Tema no reconocido: zz-nowhere" in caplog.text


def test_a_theme_the_file_no_longer_lists_leaves_the_state(project, youtube):
    _seed(project, {**{theme: EARLIER_TODAY for theme in THEMES}, "zz-retired": YESTERDAY})

    etl.main()

    assert "zz-retired" not in _state(project)


def test_when_the_budget_runs_out_the_themes_left_are_neither_fetched_nor_dated(project, monkeypatch):
    """The budget runs out during the second theme: it is not dated, and nothing after it is started."""
    monkeypatch.setattr(etl, "_RUN_START", time.monotonic())  # registered, so that the clock is put back when the test ends

    def run_out_of_time(handle, published_after=None):
        if handle == "eco-only":
            etl._RUN_START = time.monotonic() - etl.RUN_DEADLINE_SECONDS - 1  # plain assignment: this runs in a worker
        return etl.ChannelFetch([_video(f"{handle} one")])

    fake = FakeYouTube({handle: run_out_of_time for handle in MAIN_CHANNELS | DAILY_CHANNELS})
    monkeypatch.setattr(etl, "get_channel_videos_by_id", fake)

    etl.main()

    assert "aa-dev" in _state(project) and set(_state(project)) == {"aa-dev"}
    assert not fake.downloads["chill-only"] and not fake.downloads["anime-only"]


# ---------------------------------------------------------------------------
# A group of themes: one process, one state file (T-174)
#
# One process spends the run on one core (the time goes to yt-dlp's parsing, not to the network), so the themes are fetched by
# several processes at once, one per group. A group's run is ``main(topics, state_file, due_only=True)``: it takes the group's
# themes, each decides by its last fetch as in a run without topics, and what it dates goes to the group's own file.
# ---------------------------------------------------------------------------

GROUP_FILE = etl.group_state_file("main_1")


def _group_state(project: Path, state_file: str = GROUP_FILE) -> dict:
    return etl.read_fetch_state(project / "data" / "youtube" / state_file)


def test_the_state_file_of_a_group_is_protected_from_retention_and_is_no_theme(project):
    """The name is what retention protects, wherever the file sits; under any other name the file would be flagged as a stray."""
    assert GROUP_FILE == "etl_state/main_1/etl_state.json"
    path = etl.fetch_state_path(GROUP_FILE)
    assert path == project / "data" / "youtube" / "etl_state" / "main_1" / "etl_state.json"
    assert not PurePosixPath("youtube/etl_state/main_1/etl_state.json").match(VIDEOS_GLOB)  # the search reads youtube/*/youtube_videos.json

    etl.write_fetch_state(path, {"aa-dev": STAMP_NOW})
    older = path.with_name("aa-dev_20260101_000000.json")
    older.write_text("x", encoding="utf-8")
    path.with_name("aa-dev_20260102_000000.json").write_text("x", encoding="utf-8")

    marked = {action.path for action in snapshot_retention.plan_prune(project / "data", keep_last=1)}
    report = snapshot_retention.run_retention(project / "data", keep_last=1, dry_run=True)

    assert marked == {older}  # retention works in the group's folder as anywhere else: it keeps the newest snapshot and takes the older one...
    assert report.skipped_unparseable == 0  # ...and the state next to them is neither pruned nor flagged: protected by name

    stray = project / "data" / "youtube" / "etl_state_main_1.json"
    stray.write_text("{}", encoding="utf-8")
    report = snapshot_retention.run_retention(project / "data", keep_last=1, dry_run=True)
    assert report.skipped_unparseable == 1  # a state file under another name has no timestamp: counted as a stray on every pass


def test_a_group_run_fetches_its_themes_and_dates_them_in_its_own_file(project, youtube):
    etl.main(["aa-dev", "zz-chill"], state_file=GROUP_FILE, due_only=True)

    assert youtube.downloads == Counter({handle: 1 for handle in ("shared", "dev-only", "chill-only")})  # its themes alone, each channel once
    assert _titles(project, "aa-dev") == ["dev-only one", "shared one"] and _titles(project, "zz-chill") == ["chill-only one", "shared one"]
    assert _group_state(project) == {"aa-dev": STAMP_NOW, "zz-chill": STAMP_NOW}
    assert not etl.fetch_state_path().exists()  # the single-process file is not touched by a group
    assert not (project / "data" / "youtube" / "aa-economics").exists()


def test_a_group_run_leaves_a_theme_that_is_up_to_date_alone(project, youtube):
    """The cadence of a run without topics, over the group's themes: a daily theme fetched earlier today is skipped."""
    etl.write_fetch_state(etl.fetch_state_path(GROUP_FILE), {"zz-chill": EARLIER_TODAY})

    etl.main(["aa-dev", "zz-chill"], state_file=GROUP_FILE, due_only=True)

    assert youtube.downloads == Counter({handle: 1 for handle in ("shared", "dev-only")})
    assert _group_state(project) == {"aa-dev": STAMP_NOW, "zz-chill": EARLIER_TODAY}


def test_a_day_later_the_daily_themes_of_a_group_are_fetched_again(project, youtube):
    etl.write_fetch_state(etl.fetch_state_path(GROUP_FILE), {"zz-chill": YESTERDAY, "zz-anime": YESTERDAY})

    etl.main(["zz-chill", "zz-anime"], state_file=GROUP_FILE, due_only=True)

    assert youtube.downloads == Counter({handle: 1 for handle in ("chill-only", "anime-only", "shared")})
    assert _group_state(project) == {"zz-chill": STAMP_NOW, "zz-anime": STAMP_NOW}


def test_a_theme_the_file_no_longer_lists_leaves_the_state_of_its_group_too(project, youtube):
    etl.write_fetch_state(etl.fetch_state_path(GROUP_FILE), {"aa-dev": EARLIER_TODAY, "zz-retired": YESTERDAY})

    etl.main(["aa-dev"], state_file=GROUP_FILE, due_only=True)

    assert _group_state(project) == {"aa-dev": STAMP_NOW}


def test_themes_named_without_due_only_are_still_forced_into_the_state_file_given(project, youtube):
    """Naming a theme is asking for it: the command line keeps that, whichever state file it names."""
    etl.write_fetch_state(etl.fetch_state_path(GROUP_FILE), {"zz-anime": EARLIER_TODAY})

    etl.main(["zz-anime"], state_file=GROUP_FILE)

    assert youtube.downloads == {"anime-only": 1} and _group_state(project) == {"zz-anime": STAMP_NOW}


def test_a_theme_the_budget_cuts_in_a_group_run_is_dated_in_no_file(project, monkeypatch):
    """The deadline counts from the process's start in a group as in any run: the theme it cuts is not dated and nothing after it starts."""
    monkeypatch.setattr(etl, "_RUN_START", time.monotonic())  # registered, so that the clock is put back when the test ends

    def run_out_of_time(handle, published_after=None):
        if handle == "dev-only":
            etl._RUN_START = time.monotonic() - etl.RUN_DEADLINE_SECONDS - 1  # plain assignment: this runs in a worker
        return etl.ChannelFetch([_video(f"{handle} one")])

    fake = FakeYouTube({handle: run_out_of_time for handle in MAIN_CHANNELS | DAILY_CHANNELS})
    monkeypatch.setattr(etl, "get_channel_videos_by_id", fake)

    etl.main(["aa-dev", "aa-economics"], state_file=GROUP_FILE, due_only=True)

    assert set(fake.downloads) == {"shared", "dev-only"}  # cut inside its first theme; the second never started
    assert _group_state(project) == {} and not (project / "data" / "youtube" / "aa-dev" / "youtube_videos.json").exists()


# Two group runs as real processes over one temporary root: the real read, the real write, the real replace, at the same time.
# Each process waits, at its first channel, until every other one has started: both have read their state before either writes.
GROUP_WORKER = '''
import json
import sys
import time
from pathlib import Path

root, state_file, themes, name, expected, markers = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4], json.loads(sys.argv[5]), Path(sys.argv[6])

import src.utils.file_system as file_system

file_system.get_file_system_manager().project_root = Path(root)

from src.etl.goldigging import channel_topics

channel_topics.load_channel_topics = lambda: json.loads(sys.argv[7])
channel_topics._read_topics.cache_clear()

import src.etl.goldigging.goldigging_youtube_posts as etl


def answer(handle, published_after=None):
    (markers / f"{name}.started").write_text(handle, encoding="utf-8")
    deadline = time.monotonic() + 120
    while not all((markers / other).exists() for other in expected):
        if time.monotonic() > deadline:
            raise SystemExit(f"{name}: the other run never started")
        time.sleep(0.02)
    return etl.ChannelFetch([
        {"title": f"{handle} one", "url": f"https://www.youtube.com/watch?v=aaaaaaaaaaa", "channel": "fixture", "published_at": "2026-11-29T12:00:00Z", "description": "", "views": 1, "length": 60, "thumbnail": "", "metadata": {"api_source": "yt_dlp", "processed_at": "2026-11-29T12:00:00"}}
    ])


etl.get_channel_videos_by_id = answer
etl.main(topics=themes, state_file=state_file, due_only=True)
'''


def _run_groups_at_the_same_time(project: Path, *runs: tuple[str, str, list[str]]) -> list[subprocess.CompletedProcess]:
    """One process per ``(name, state file, themes)``, started together; what each printed is kept for the failure message."""
    markers = project / "markers"
    markers.mkdir()
    expected = [f"{name}.started" for name, _, _ in runs]
    environment = {**os.environ, "PYTHONPATH": str(REPO_ROOT), "WATCHTOWER_PROJECT_ROOT": str(project), "PYTHONIOENCODING": "utf-8"}
    processes = [
        subprocess.Popen([sys.executable, "-c", GROUP_WORKER, str(project), state_file, json.dumps(themes), name, json.dumps(expected), str(markers), json.dumps(THEMES)], cwd=REPO_ROOT, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        for name, state_file, themes in runs
    ]
    results = []
    for process in processes:
        stdout, stderr = process.communicate(timeout=240)
        results.append(subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr))
    for result in results:
        assert result.returncode == 0, f"exit {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr[-3000:]}"
    return results


def test_two_groups_recording_at_the_same_time_each_keep_their_own_record(tmp_path):
    """Two processes, one temporary root, the real file code: what each group fetched is dated in its group's file, none of it lost."""
    _run_groups_at_the_same_time(tmp_path, ("dev", etl.group_state_file("main_1"), ["aa-dev"]), ("eco", etl.group_state_file("main_2"), ["aa-economics"]))

    first, second = _group_state(tmp_path, etl.group_state_file("main_1")), _group_state(tmp_path, etl.group_state_file("main_2"))
    assert set(first) == {"aa-dev"} and set(second) == {"aa-economics"}
    assert all(etl._utc_moment(when) is not None for when in (*first.values(), *second.values()))
    assert sorted(_titles(tmp_path, "aa-dev")) == ["dev-only one", "shared one"] and _titles(tmp_path, "aa-economics") == ["eco-only one"]  # same date for every video: channel order
    assert not (tmp_path / "data" / "youtube" / "etl_state.json").exists()


def test_two_runs_that_share_one_state_file_lose_a_record_which_is_why_each_group_has_its_own(tmp_path):
    """Both read the empty state, both fetch, both write the whole state: the second write replaces the first, and one theme is dated by nothing.

    Both themes were fetched and their files written; it is the dating that is lost, so the theme is fetched again next cycle
    for nothing. As long as the single file has no lock, this is what sharing it costs.
    """
    _run_groups_at_the_same_time(tmp_path, ("dev", "etl_state.json", ["aa-dev"]), ("eco", "etl_state.json", ["aa-economics"]))

    assert _titles(tmp_path, "aa-dev") and _titles(tmp_path, "aa-economics")
    assert len(etl.read_fetch_state(etl.fetch_state_path())) == 1  # one of the two, whichever wrote last


def test_over_two_days_the_groups_together_fetch_what_one_process_would(monkeypatch):
    """The real channels.json, the real groups, a YouTube that answers for every handle.

    Over three rounds (first day, the same day again, the next day) the themes the groups fetch together are the themes
    ``theme_is_due`` names over every group's state merged, which is the state one process would hold; and the merged state
    after each round is what one process would have written. Cutting the themes by groups changes nothing about the cadence.
    """
    topics = _real_topics()
    assert theme_groups.coverage_problems(topics) == []
    monkeypatch.setattr(etl, "CHANNEL_TOPICS", topics)
    monkeypatch.setattr(channel_topics, "load_channel_topics", lambda: topics)
    channel_topics._read_topics.cache_clear()
    handles = {handle for topic in topics.values() for handle in topic["channels"]}
    fake = FakeYouTube({handle: etl.ChannelFetch([_video(f"{handle} one")]) for handle in handles})
    monkeypatch.setattr(etl, "get_channel_videos_by_id", fake)

    def frozen(day: datetime):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return day.astimezone(tz) if tz is not None else day.replace(tzinfo=None)

        return Clock

    def run_groups() -> Counter:
        """Every group as its entry script runs it; how many times each handle was then downloaded."""
        downloaded = Counter()
        for group, themes in theme_groups.GROUPS.items():
            fake.downloads.clear()
            etl.main(topics=list(themes), state_file=etl.group_state_file(group), due_only=True)
            assert set(fake.downloads) <= {handle for theme in themes for handle in topics[theme]["channels"]}  # a group fetches its themes' channels alone
            downloaded.update(fake.downloads)
        return downloaded

    def merged_state() -> dict[str, str]:
        state: dict[str, str] = {}
        for group in theme_groups.GROUPS:
            state.update(etl.read_fetch_state(etl.fetch_state_path(etl.group_state_file(group))))
        return state

    def due(clock) -> set[str]:
        return {theme for theme in topics if etl.theme_is_due(theme, merged_state(), clock.now(timezone.utc))}

    # A handle under themes of two groups is downloaded once per group: each process has its own cache.
    def expected_downloads(groups: list[str]) -> Counter:
        counts: Counter = Counter()
        for name in groups:
            counts.update({handle for theme in theme_groups.GROUPS[name] for handle in topics[theme]["channels"]})
        return counts

    main_groups = [group for group in theme_groups.GROUPS if group.startswith(theme_groups.MAIN_GROUP_PREFIX)]
    main = {theme for theme in topics if channel_topics.is_main_theme(theme)}
    assert theme_groups.coverage_problems() == [] and 0 < len(main_groups) < len(theme_groups.GROUPS) and 0 < len(main) < len(topics)

    assert due(_FrozenDatetime) == set(topics)  # nothing dated yet: everything is due, and everything is fetched
    assert run_groups() == expected_downloads(list(theme_groups.GROUPS))
    assert merged_state() == {theme: STAMP_NOW for theme in topics}

    assert due(_FrozenDatetime) == main  # the same day: the daily themes are up to date in their own group's file, and no group fetches them
    assert run_groups() == expected_downloads(main_groups)
    assert merged_state() == {theme: STAMP_NOW for theme in topics}

    monkeypatch.setattr(etl, "datetime", frozen(NOW + timedelta(days=1)))
    assert due(etl.datetime) == set(topics)  # the next day: everything again, dated by the group that fetched it
    assert run_groups() == expected_downloads(list(theme_groups.GROUPS))
    assert merged_state() == {theme: (NOW + timedelta(days=1)).isoformat(timespec="seconds") for theme in topics}
    assert not etl.fetch_state_path().exists()  # the single-process file is never written by a group
