"""Unit tests for the YouTube Shorts metadata ETL: a run that reads nothing fails instead of exiting 0.

Since T-362 / T-363 a channel whose shorts yt-dlp could not read ends the run with ``RuntimeError``. Under
the module's ``ignoreerrors`` option yt-dlp answers such a channel with ``None`` (it swallows the
extractor's error and prints the cause to stderr), the same as a network error or a bot check: the run
does not tell them apart. Nothing here reaches YouTube: ``yt_dlp.YoutubeDL`` is faked at the module's
namespace and the project root is ``tmp_path``.
"""

import argparse
import json
import logging

import pytest

from src.etl import youtube_shorts_ocr_etl as etl

OUTPUT = "data/youtube/setupsaitony/youtube_videos.json"  # the folder the module derives from TARGET_CHANNEL_URL
ARGS = argparse.Namespace(limit=50, days=30)
PREVIOUS = [  # the file of the last good run: one video outside this read, one that this read refreshes
    {
        "id": "old",
        "title": "An old short",
        "url": "https://www.youtube.com/shorts/old",
        "thumbnail": None,
        "published_at": "2026-08-01T00:00:00",
        "description": "",
        "views": 1,
        "length": 10,
        "channel": "setupsaitony",
        "fetched_at": "2026-08-02T00:00:00",
    },
    {
        "id": "fresh",
        "title": "Yesterday's title",
        "url": "https://www.youtube.com/shorts/fresh",
        "thumbnail": None,
        "published_at": "2026-08-26T00:00:00",
        "description": "",
        "views": 5,
        "length": 20,
        "channel": "setupsaitony",
        "fetched_at": "2026-08-27T00:00:00",
    },
]


def _entry(video_id, title, views):
    """A flat playlist entry, as yt-dlp's ``url_result`` builds it: an id, a title and a URL, no upload date."""
    return {
        "_type": "url",
        "ie_key": "Youtube",
        "id": video_id,
        "title": title,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "view_count": views,
        "thumbnail": f"https://i.ytimg.com/vi/{video_id}/hq.jpg",
        "duration": 42,
    }


PLAYLIST = {
    "_type": "playlist",
    "id": "UUSH_setupsaitony",
    "title": "shorts",
    "uploader": "Setups AI Tony",
    "entries": [_entry("fresh", "A fresh title", 9), _entry("new", "A new short", 7)],
}


class _FakeYoutubeDL:
    """What ``yt_dlp.YoutubeDL`` answers for the channel, and the calls it received."""

    answer: dict | None = PLAYLIST
    calls: list[tuple[str, bool]] = []

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def extract_info(self, url, download=True):
        _FakeYoutubeDL.calls.append((url, download))
        return _FakeYoutubeDL.answer


def _fake(monkeypatch, tmp_path, answer):
    """Point the module at ``tmp_path`` and make yt-dlp answer ``answer``."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(_FakeYoutubeDL, "answer", answer)
    _FakeYoutubeDL.calls = []
    monkeypatch.setattr(etl.yt_dlp, "YoutubeDL", _FakeYoutubeDL)


def _with_previous_file(root):
    """The last good run under the temporary root; nothing else was ever written there."""
    path = root / OUTPUT
    path.parent.mkdir(parents=True)
    path.write_bytes(json.dumps(PREVIOUS, indent=2).encode())
    return path


def _files(root):
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def test_a_channel_that_cannot_be_read_fails_the_run_and_keeps_the_previous_file(monkeypatch, tmp_path, caplog):
    """yt-dlp answered ``None``: today's warning is still logged, then the run ends and nothing is written."""
    _fake(monkeypatch, tmp_path, None)
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    caplog.set_level(logging.INFO, logger="youtube_shorts_etl")

    with pytest.raises(RuntimeError, match="YouTube Shorts Metadata ETL read nothing: the channel's shorts could not be read"):
        etl.main(ARGS)

    assert "No result from yt-dlp" in caplog.text  # today's line, kept
    assert previous.read_bytes() == json.dumps(PREVIOUS, indent=2).encode()
    assert _files(tmp_path) == before  # no new file, no dated copy of a failure
    assert _FakeYoutubeDL.calls == [(etl.TARGET_CHANNEL_URL, False)]  # the one read, as before


def test_a_channel_that_cannot_be_read_creates_nothing_on_a_first_run(monkeypatch, tmp_path):
    """The channel folder used to be made before the read: a run that reads nothing creates nothing."""
    _fake(monkeypatch, tmp_path, None)

    with pytest.raises(RuntimeError, match="ETL read nothing"):
        etl.main(ARGS)

    assert not (tmp_path / "data").exists()


def test_a_channel_with_videos_is_saved_as_before(monkeypatch, tmp_path):
    _fake(monkeypatch, tmp_path, PLAYLIST)
    previous = _with_previous_file(tmp_path)

    etl.main(ARGS)

    saved = json.loads(previous.read_text(encoding="utf-8"))
    assert [video["id"] for video in saved] == ["old", "fresh", "new"]  # merged by id, in the module's sort order
    assert saved[0] == PREVIOUS[0]  # outside this read: untouched
    assert saved[1]["title"] == "A fresh title" and saved[1]["views"] == 9  # refreshed by this read
    assert {key: value for key, value in saved[2].items() if key != "fetched_at"} == {
        "id": "new",
        "title": "A new short",
        "url": "https://www.youtube.com/shorts/new",  # the watch URL of the entry, rewritten for a shorts channel
        "thumbnail": "https://i.ytimg.com/vi/new/hq.jpg",
        "published_at": "",  # a flat entry carries no upload date
        "description": "",
        "views": 7,
        "length": 42,
        "channel": "Setups AI Tony",
    }
    assert _FakeYoutubeDL.calls == [(etl.TARGET_CHANNEL_URL, False)]
    assert _files(tmp_path) == {OUTPUT}  # the one output file: no dated copy
