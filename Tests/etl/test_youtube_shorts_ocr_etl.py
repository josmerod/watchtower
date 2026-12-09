"""Unit tests for the YouTube Shorts metadata ETL: a run that reads nothing fails instead of exiting 0.

Since T-362 / T-363 a channel whose shorts yt-dlp answered ``None`` ends the run with ``RuntimeError``. Under
the module's ``ignoreerrors`` option that is one of the shapes a failed read takes. The others (an exception
raised while the tab is read, a tab whose entries none is a video, a tab that holds no short and was recorded
as one) were logged, or not, and ended with exit 0 (T-376). Nothing here reaches YouTube:
``yt_dlp.YoutubeDL`` is faked at the module's namespace and the project root is ``tmp_path``; one test runs
the real library, offline, over a tab of its own.

Since T-376 the module takes no ``--days``: the option was passed to yt-dlp under a name the library reads
on its command line alone, and a flat listing states no upload date for any short to compare a window with.

Since T-496 a file of the run before that cannot be read whole ends the run before the channel is asked:
the file keeps the shorts the tab no longer lists. Its reading is in the table of
``test_unreadable_previous_file.py``; here the run.
"""

import argparse
import json
import logging
from datetime import UTC, datetime

import pytest
import yt_dlp
from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import DateRange, DownloadError

from src.etl import youtube_shorts_ocr_etl as etl
from src.etl.previous_file import ENDS_HERE
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from Tests.etl.clocks import madrid_clock, utc_clock

FETCHED = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)  # the moment of the run in the tests of the stamps

OUTPUT = "data/youtube/setupsaitony/youtube_videos.json"  # the folder the module derives from TARGET_CHANNEL_URL
FAILED_LINE = "YouTube Shorts Metadata ETL failed: the channel's shorts could not be read; nothing was saved and the previous file is kept"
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
TAB = {"_type": "playlist", "id": "UUSH_setupsaitony", "title": "shorts", "uploader": "Setups AI Tony"}  # the tab itself, without its shorts


def _args() -> argparse.Namespace:
    """The command line of a run without options."""
    return etl.parse_args([])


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


PLAYLIST = {**TAB, "entries": [_entry("fresh", "A fresh title", 9), _entry("new", "A new short", 7)]}


def _listing_that_breaks_after_the_first_short(url):
    """A tab that yields one short and then raises, as a connection that drops mid-listing does."""

    def entries():
        yield _entry("fresh", "A fresh title", 9)
        raise DownloadError("ERROR: the connection dropped while the listing was read")

    return {**TAB, "entries": entries()}


class _FakeYoutubeDL:
    """What ``yt_dlp.YoutubeDL`` answers for the channel, and what it was asked.

    ``answer`` is a dict, a callable that builds one from the address, or an exception to raise.
    """

    answer: object = PLAYLIST
    asked: list[dict] = []
    calls: list[tuple[str, bool]] = []

    def __init__(self, opts):
        self.opts = opts
        _FakeYoutubeDL.asked.append(opts)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def extract_info(self, url, download=True):
        _FakeYoutubeDL.calls.append((url, download))
        answer = _FakeYoutubeDL.answer
        if isinstance(answer, BaseException):
            raise answer
        return answer(url) if callable(answer) else answer


def _fake(monkeypatch, tmp_path, answer):
    """Point the module at ``tmp_path`` and make yt-dlp answer ``answer``."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(_FakeYoutubeDL, "answer", answer)
    _FakeYoutubeDL.calls = []
    _FakeYoutubeDL.asked = []
    monkeypatch.setattr(etl.yt_dlp, "YoutubeDL", _FakeYoutubeDL)


def _read(limit=50):
    """One read of the channel's tab through the module."""
    return etl.get_video_metadata(etl.TARGET_CHANNEL_URL, limit)


def _with_previous_file(root):
    """The last good run under the temporary root; nothing else was ever written there."""
    path = root / OUTPUT
    path.parent.mkdir(parents=True)
    path.write_bytes(json.dumps(PREVIOUS, indent=2).encode())
    return path


def _files(root):
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def _error_lines(caplog):
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]


def test_a_channel_that_cannot_be_read_fails_the_run_and_keeps_the_previous_file(monkeypatch, tmp_path, caplog):
    """yt-dlp answered ``None``: today's warning is still logged, then the run ends and nothing is written."""
    _fake(monkeypatch, tmp_path, None)
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    caplog.set_level(logging.INFO)

    with pytest.raises(RuntimeError, match="YouTube Shorts Metadata ETL read nothing: the channel's shorts could not be read"):
        etl.main(_args())

    assert "No result from yt-dlp" in caplog.text  # today's line, kept
    assert FAILED_LINE in _error_lines(caplog)  # and the reason in the common log, not in the traceback alone
    assert previous.read_bytes() == json.dumps(PREVIOUS, indent=2).encode()
    assert _files(tmp_path) == before  # no new file, no dated copy of a failure
    assert _FakeYoutubeDL.calls == [(etl.TARGET_CHANNEL_URL, False)]  # the one read, as before


def test_a_channel_that_cannot_be_read_creates_nothing_on_a_first_run(monkeypatch, tmp_path):
    """The channel folder used to be made before the read: a run that reads nothing creates nothing."""
    _fake(monkeypatch, tmp_path, None)

    with pytest.raises(RuntimeError, match="ETL read nothing"):
        etl.main(_args())

    assert not (tmp_path / "data").exists()


def test_a_channel_with_videos_is_saved_as_before(monkeypatch, tmp_path):
    _fake(monkeypatch, tmp_path, PLAYLIST)
    previous = _with_previous_file(tmp_path)

    etl.main(_args())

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


@pytest.mark.parametrize("clock", [madrid_clock(FETCHED), utc_clock(FETCHED)], ids=["a machine in Madrid", "a machine in UTC"])
def test_the_stamp_of_a_short_read_in_this_run_names_utc_with_its_zone_whatever_the_clock_of_the_machine(monkeypatch, tmp_path, clock):
    """``fetched_at`` of a short read in this run is an aware instant in UTC: the search and the API read it as one.

    It was the wall clock of the machine without a zone: in the container the hour of Madrid, written as if it were UTC.
    A short outside this read keeps the stamp it came with.
    """
    _fake(monkeypatch, tmp_path, PLAYLIST)
    previous = _with_previous_file(tmp_path)
    monkeypatch.setattr(etl, "datetime", clock)
    monkeypatch.setattr(etl, "utc_now", lambda: FETCHED.replace(tzinfo=None))

    etl.main(_args())

    saved = json.loads(previous.read_text(encoding="utf-8"))
    assert [video["id"] for video in saved] == ["old", "fresh", "new"]
    assert saved[0] == PREVIOUS[0]  # outside this read: untouched, with the stamp it came with
    assert {video["fetched_at"] for video in saved[1:]} == {"2026-12-06T12:00:00+00:00"}


def test_the_read_asks_for_a_flat_listing_and_no_date_window(monkeypatch, tmp_path):
    """One read of the channel's tab: flat, its first ``limit`` entries, and no date window among the options."""
    _fake(monkeypatch, tmp_path, PLAYLIST)

    _read(limit=7)

    (options,) = _FakeYoutubeDL.asked
    assert options["extract_flat"] is True
    assert options["playlistend"] == 7
    assert not {"dateafter", "datebefore", "daterange"} & options.keys()  # a window here would not be read, and could not be honoured


class _ShortsTab(InfoExtractor):
    """A channel tab that lists three shorts and states no upload date for any of them, as a flat listing does."""

    IE_NAME = "fake_shorts_tab"
    _VALID_URL = r"fake://channel/(?P<id>[^/]+)/shorts"
    IDS = ("abcdefghij1", "abcdefghij2", "abcdefghij3")  # eleven characters each: the length of a video id

    def _real_extract(self, url):
        entries = [self.url_result(f"https://www.youtube.com/watch?v={video_id}", ie_key="Youtube", video_id=video_id, title=f"short {number}") for number, video_id in enumerate(self.IDS, start=1)]
        return self.playlist_result(entries, self._match_id(url), "shorts")


def test_no_date_window_can_reach_the_shorts_of_a_flat_tab():
    """The real ``yt_dlp.YoutubeDL``, offline, over a tab of the test's own: a window drops nothing here.

    The library reads ``dateafter`` on its command line alone; inside the options it is ignored. The one window
    ``YoutubeDL`` reads, ``daterange``, is applied to an entry that states its upload date, and a flat entry
    states none. So a window that no date can satisfy keeps every short of the tab all the same: this read
    cannot honour a window, which is why the module asks for none.
    """
    options = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "extract_flat": True,
        "playlistend": 50,
        "dateafter": "20200101",  # what the module used to pass, to no effect
        "daterange": DateRange("20990101"),
        "allowed_extractors": ["fake_shorts_tab"],  # nothing of the library is asked for the tab, so nothing is fetched
        "cachedir": False,
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        ydl.add_info_extractor(_ShortsTab())
        tab = ydl.extract_info("fake://channel/somechannel/shorts", download=False)

    entries = list(tab["entries"])
    assert [entry["id"] for entry in entries] == list(_ShortsTab.IDS)  # every short listed, the window notwithstanding
    assert not any("upload_date" in entry for entry in entries)  # nothing in an entry for a window to compare


def test_the_command_line_takes_no_day_option(capsys):
    """``--days`` is gone from the command line: it was never applied, and this read cannot apply it."""
    assert vars(etl.parse_args([])) == {"limit": 50}
    assert vars(etl.parse_args(["--limit", "7"])) == {"limit": 7}

    with pytest.raises(SystemExit) as stopped:
        etl.parse_args(["--days", "30"])
    assert stopped.value.code == 2
    assert "unrecognized arguments: --days 30" in capsys.readouterr().err


def test_an_empty_shorts_tab_is_an_answer_and_leaves_the_last_file_as_it_was(monkeypatch, tmp_path, caplog):
    """A tab that holds no short is an answer: nothing is recorded (not the tab itself, as it used to be), exit 0."""
    _fake(monkeypatch, tmp_path, {**TAB, "entries": []})
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    caplog.set_level(logging.INFO)

    etl.main(_args())

    assert "No videos found." in caplog.text
    assert _error_lines(caplog) == []
    assert previous.read_bytes() == json.dumps(PREVIOUS, indent=2).encode()
    assert _files(tmp_path) == before


def test_an_empty_shorts_tab_on_a_first_run_creates_nothing(monkeypatch, tmp_path):
    _fake(monkeypatch, tmp_path, {**TAB, "entries": []})

    etl.main(_args())

    assert not (tmp_path / "data").exists()  # no folder, no file: there is nothing to record


def test_a_tab_whose_entries_none_is_a_video_fails_the_run_and_keeps_the_previous_file(monkeypatch, tmp_path, caplog):
    """Entries were listed and not one could be read: a failed run, not a file holding records without data."""
    _fake(monkeypatch, tmp_path, {**TAB, "entries": [None, {"title": "a listing with no id"}]})
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    caplog.set_level(logging.INFO)

    with pytest.raises(RuntimeError, match="ETL read nothing"):
        etl.main(_args())

    assert "The shorts tab listed 2 entries and none could be read" in _error_lines(caplog)
    assert FAILED_LINE in _error_lines(caplog)
    assert previous.read_bytes() == json.dumps(PREVIOUS, indent=2).encode()
    assert _files(tmp_path) == before


def test_an_exception_before_a_single_short_was_read_fails_the_run_and_keeps_the_previous_file(monkeypatch, tmp_path, caplog):
    """What ``ignoreerrors`` lets through used to be logged and forgotten: it fails the run now.

    The error line names the class of the exception. Its message is left out: yt-dlp's quote the address it
    could not read.
    """
    _fake(monkeypatch, tmp_path, DownloadError("ERROR: the address of a channel is quoted here"))
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    caplog.set_level(logging.INFO)

    with pytest.raises(RuntimeError, match="ETL read nothing"):
        etl.main(_args())

    error_lines = _error_lines(caplog)
    assert "Error fetching metadata: DownloadError" in error_lines
    assert FAILED_LINE in error_lines
    assert all("the address of a channel" not in line and "youtube" not in line for line in error_lines)
    assert previous.read_bytes() == json.dumps(PREVIOUS, indent=2).encode()
    assert _files(tmp_path) == before


def test_a_fault_after_some_shorts_were_read_saves_them_as_before(monkeypatch, tmp_path):
    """A listing that breaks after its first short: that short is saved and the run ends 0, as a read that got something always did.

    The module used to count the listing before reading it, and the count is where a listing half read broke: nothing was saved, silently.
    """
    _fake(monkeypatch, tmp_path, _listing_that_breaks_after_the_first_short)
    previous = _with_previous_file(tmp_path)

    etl.main(_args())

    saved = json.loads(previous.read_text(encoding="utf-8"))
    assert [video["id"] for video in saved] == ["old", "fresh"]  # the old one outside this read, the fresh one read before the break
    assert saved[1]["title"] == "A fresh title"  # refreshed by this read
    assert _files(tmp_path) == {OUTPUT}


def test_a_failed_run_leaves_its_error_line_in_the_common_log(monkeypatch, tmp_path):
    """The module's logger is one the common logging wired: its error line reaches a handler on the root logger.

    The console and the rotating file of the project hang off the root logger, configured once per process
    by the first ``get_logger`` call. A logger a module took under a name of its own without that call
    would reach stderr alone.
    """
    _fake(monkeypatch, tmp_path, None)
    lines = []
    handler = logging.Handler()
    handler.emit = lambda record: lines.append((record.name, record.levelname, record.getMessage()))
    logging.getLogger().addHandler(handler)
    try:
        with pytest.raises(RuntimeError, match="ETL read nothing"):
            etl.main(_args())
    finally:
        logging.getLogger().removeHandler(handler)

    assert etl.logger.name == "src.etl.youtube_shorts_ocr_etl"  # the module's own name: get_logger(__name__)
    assert ("src.etl.youtube_shorts_ocr_etl", "ERROR", FAILED_LINE) in lines


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


def test_a_previous_file_that_cannot_be_read_whole_ends_the_run_before_the_channel_is_asked(monkeypatch, tmp_path, caplog):
    """The file of the run before keeps the shorts the tab no longer lists. Until 2026-12-09 one that could not be read was
    replaced by what this run read, and every older short was lost with exit 0 (T-496). The run ends here: the channel is
    not asked, nothing is written, and one line says how the file could not be read."""
    _fake(monkeypatch, tmp_path, PLAYLIST)
    previous = _with_previous_file(tmp_path)
    held = json.dumps(PREVIOUS, indent=2).encode()[:-12]  # cut where a run died while writing
    previous.write_bytes(held)
    before = _files(tmp_path)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(ETLError) as caught:
        etl.main(_args())

    reason = f"The file of the run before could not be read whole (JSONDecodeError: {_what_the_decoder_says(held.decode())}): {ENDS_HERE}"
    assert error_text(caught.value) == f"ETLError: {reason}"
    assert _error_lines(caplog) == [reason]
    assert previous.read_bytes() == held
    assert _files(tmp_path) == before
    assert _FakeYoutubeDL.calls == []  # the channel was not asked


def test_a_first_run_with_no_previous_file_saves_what_it_reads(monkeypatch, tmp_path):
    """No file of a run before is the first run, not an error: what the tab lists is saved, and the tab is asked once."""
    _fake(monkeypatch, tmp_path, PLAYLIST)

    etl.main(_args())

    saved = json.loads((tmp_path / OUTPUT).read_text(encoding="utf-8"))
    assert [video["id"] for video in saved] == ["fresh", "new"]
    assert _FakeYoutubeDL.calls == [(etl.TARGET_CHANNEL_URL, False)]
