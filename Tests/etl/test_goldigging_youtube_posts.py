"""Tests for the fetch cadence of the goldigging YouTube ETL (T-138, T-174).

The main themes, the keys of ``channels.json`` under ``aa-``, are fetched on every run and every other theme once per UTC day.
``data/youtube/etl_state.json`` dates, per theme, the end of its last complete fetch; a theme whose fetch failed in part, or
that the run's budget cut short, is not dated and is fetched again next cycle.

yt-dlp never runs here: ``get_channel_videos_by_id`` is replaced by a function that answers from a table and counts its
calls, and the tests of the levels under it hand in a fake ``YoutubeDL``. Everything is written under ``tmp_path``, which
stands in for the project root, so no test reads or writes a ``data/`` folder. The real ``channels.json`` is read where a
test says so: it is a tracked config file.
"""

import json
import logging
import re
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import md5
from pathlib import Path, PurePosixPath

import pytest

import src.etl.goldigging.goldigging_youtube_posts as etl
from src.etl.goldigging import channel_topics
from src.services.content_search import VIDEOS_GLOB
from src.utils import snapshot_retention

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
    """``yt_dlp.YoutubeDL`` as the ETL uses it: a context manager whose ``extract_info`` answers by URL."""

    def __init__(self, listings: dict, details: dict):
        self.listings = listings
        self.details = details
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        self.calls.append(url)
        if url.endswith("/videos"):
            handle = url.split("/")[-2]
            if handle in self.listings:
                return self.listings[handle]
            raise LookupError("no such channel")  # what every URL form of an unknown channel raises
        video_id = url.split("v=")[1]
        return self.details.get(video_id)


def _listing(*entries: tuple) -> dict:
    """A channel tab: ``(id, days ago)`` per video, or ``(id, None)`` for one whose date the listing does not give."""
    return {"entries": [{"id": video_id, "timestamp": (NOW - timedelta(days=days)).timestamp() if days is not None else None} for video_id, days in entries]}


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
    etl.CHANNEL_CACHE.clear()
    etl.VIDEO_CACHE.clear()
    yield tmp_path
    channel_topics._read_topics.cache_clear()
    etl._FETCHED.clear()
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
    """255 entries, 249 handles on 2026-11-30: the five that sit under two themes are not downloaded twice."""
    topics = channel_topics.load_channel_topics()
    fake = FakeYouTube({handle: etl.ChannelFetch([_video(f"{handle} one")]) for topic in topics.values() for handle in topic["channels"]})
    monkeypatch.setattr(etl, "get_channel_videos_by_id", fake)

    for theme, topic in topics.items():
        results = etl.fetch_channels(topic["channels"])
        assert [result.videos[0]["title"] for result in results] == [f"{handle} one" for handle in topic["channels"]], theme

    entries = sum(len(topic["channels"]) for topic in topics.values())
    assert set(fake.downloads.values()) == {1} and sum(fake.downloads.values()) < entries  # some handles sit under two themes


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


# ---------------------------------------------------------------------------
# Complete or not: only a complete fetch dates a theme
# ---------------------------------------------------------------------------


def test_a_channel_that_gives_no_answer_keeps_the_theme_from_counting_as_fetched(project, monkeypatch):
    """Its videos are missing this run, not gone: the theme is written as far as it could be, and fetched again next cycle."""
    monkeypatch.setattr(etl, "get_channel_videos_by_id", FakeYouTube({"shared": etl.ChannelFetch([], resolved=False), "dev-only": etl.ChannelFetch([_video("dev one")])}))

    assert etl.process_topic("aa-dev", THEMES["aa-dev"]["channels"]) is False
    assert _titles(project, "aa-dev") == ["dev one"]


def test_a_video_without_details_keeps_the_theme_from_counting_as_fetched(project, monkeypatch, caplog):
    monkeypatch.setattr(etl, "get_channel_videos_by_id", FakeYouTube({"shared": etl.ChannelFetch([_video("shared one")], missing=("bbbbbbbbbbb",)), "dev-only": etl.ChannelFetch([_video("dev one")])}))
    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        assert etl.process_topic("aa-dev", THEMES["aa-dev"]["channels"]) is False
    assert _titles(project, "aa-dev") == ["shared one", "dev one"]
    assert "descarga incompleta" in caplog.text and "bbbbbbbbbbb" in caplog.text and "shared" in caplog.text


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
    assert sorted(video["title"] for video in result.videos) == ["first", "third"]  # two workers: order is whatever finished first
    assert sorted(result.missing) == ["bbbbbbbbbbb"]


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

    videos, missing, cut = etl.process_video_batch(["aaaaaaaaaaa", "bbbbbbbbbbb"], FakeYoutubeDL({}, {}))

    assert videos == [] and missing == [] and cut is True  # whatever was fetched is dropped: the run is over


def test_a_video_batch_that_runs_to_the_end_is_not_cut(monkeypatch):
    monkeypatch.setattr(etl, "get_cached_video_info", lambda video_id, ydl: _details(video_id, video_id, 1))
    monkeypatch.setattr(etl, "_RUN_START", time.monotonic())

    videos, missing, cut = etl.process_video_batch(["aaaaaaaaaaa", "bbbbbbbbbbb"], FakeYoutubeDL({}, {}))

    assert sorted(video["title"] for video in videos) == ["aaaaaaaaaaa", "bbbbbbbbbbb"] and missing == [] and cut is False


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


def test_an_incomplete_theme_is_not_dated_and_the_next_cycle_fetches_it_again(project, monkeypatch):
    monkeypatch.setattr(etl, "CHANNEL_TOPICS", {**THEMES, "zz-anime": {"description": "anime", "channels": ["anime-only", "anime-two"]}})
    _seed(project, {**{theme: EARLIER_TODAY for theme in THEMES}, "zz-anime": YESTERDAY})
    answers = {handle: etl.ChannelFetch([_video(f"{handle} one")]) for handle in MAIN_CHANNELS | DAILY_CHANNELS | {"anime-two"}}
    answers["anime-only"] = etl.ChannelFetch([], resolved=False)  # YouTube gives no answer this time
    fake = FakeYouTube(answers)
    monkeypatch.setattr(etl, "get_channel_videos_by_id", fake)

    etl.main()

    # The theme is written as far as this run could make it, as it always was, and dated only when nothing is missing.
    assert _titles(project, "zz-anime") == ["anime-two one"]
    assert _state(project) == {theme: STAMP_NOW for theme in ("aa-dev", "aa-economics")} | {"zz-chill": EARLIER_TODAY, "zz-anime": YESTERDAY}

    fake.downloads.clear()
    answers["anime-only"] = etl.ChannelFetch([_video("anime-only one")])
    etl.main()

    assert fake.downloads == Counter({handle: 1 for handle in MAIN_CHANNELS | {"anime-only", "anime-two"}})
    assert _titles(project, "zz-anime") == ["anime-only one", "anime-two one"]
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
