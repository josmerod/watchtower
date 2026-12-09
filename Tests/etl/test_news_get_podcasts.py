"""Podcasts: a run that reads nothing ends with an error and keeps the previous files (the T-362 / T-363 rule).

The module reads its feeds into one file. A feed that fails is logged and skipped as before; a run fails only when no
feed gave an episode. Until the change such a run logged a warning and exited 0, and the cycle said SUCCESS.

Since T-413 the file of a run where a feed gave no episode keeps the episodes that feed had in the previous file, with
their dates as they are, and a warning says so: until then they were gone from the file until the feed answered again.

No test touches the network: ``requests.get`` is faked. No test reads or writes a real ``data/``: the project root is
``tmp_path``.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import requests

from src.etl.news import news_get_podcasts as etl
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.utils import file_system
from Tests.etl.clocks import madrid_clock

PUBLISHED = "Fri, 05 Dec 2026 09:00:00 GMT"
PREVIOUS = b'[{"title": "yesterday"}]\n'
FIRST = next(iter(etl.PODCAST_FEEDS))  # the first feed of the dictionary
FOLDERS = ("data", "podcasts")


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed: one ``<item>`` per argument, and a channel with nothing when there is none."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>Podcast</title><link>https://example.com/</link><description>episodes</description>' + "".join(items) + "</channel></rss>"
    ).encode("utf-8")


def _episode(source: str) -> str:
    """One ``<item>``: an episode named after its feed, so that no two feeds share one."""
    link = f"https://example.com/{source}"
    return f"<item><title>Episode of {source}</title><link>{link}</link><guid>{link}</guid><pubDate>{PUBLISHED}</pubDate></item>"


class _Response:
    def __init__(self, content: bytes) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None


def _answer(monkeypatch: pytest.MonkeyPatch, answers: dict[str, bytes | type[Exception]]) -> list[str]:
    """Make ``requests.get`` give each URL its answer, a feed in bytes or an error to raise. Returns what was asked, in order."""
    asked: list[str] = []

    def get(url: str, headers: dict[str, str] | None = None, timeout: int | None = None) -> _Response:
        asked.append(url)
        answer = answers[url]
        if isinstance(answer, type):
            raise answer("no answer")
        return _Response(answer)

    monkeypatch.setattr(etl.requests, "get", get)
    return asked


def _healthy(overrides: dict[str, bytes | type[Exception]]) -> dict[str, bytes | type[Exception]]:
    """Every feed with one episode of its own, except the ones in ``overrides``."""
    return {url: _rss(_episode(source)) for source, url in etl.PODCAST_FEEDS.items()} | overrides


def _previous(root: Path) -> Path:
    """The two files of the last good run. A failed run must leave every one as it is."""
    folder = root.joinpath(*FOLDERS)
    folder.mkdir(parents=True)
    for name in ("podcasts_latest.json", "podcasts_latest.csv"):
        (folder / name).write_bytes(PREVIOUS)
    return folder


def _assert_kept(folder: Path) -> None:
    assert sorted(path.name for path in folder.iterdir()) == ["podcasts_latest.csv", "podcasts_latest.json"]  # no timestamped copy of a failed run
    for name in ("podcasts_latest.json", "podcasts_latest.csv"):
        assert (folder / name).read_bytes() == PREVIOUS


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the podcasts tests never touch the network")

    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Every path the module resolves lands under ``tmp_path``: its own project root, and the one of ``ensure_directories``."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)
    return tmp_path


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Collect every pause instead of waiting."""
    pauses: list[float] = []
    monkeypatch.setattr(etl.time, "sleep", pauses.append)
    return pauses


def test_a_failed_request_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """Every feed refuses the connection: each is tried three times, nothing is read and the run fails."""
    folder = _previous(root)
    asked = _answer(monkeypatch, dict.fromkeys(etl.PODCAST_FEEDS.values(), requests.ConnectionError))

    with pytest.raises(RuntimeError, match="Podcasts ETL read nothing"):
        etl.main()

    assert asked == [url for url in etl.PODCAST_FEEDS.values() for _ in range(3)]  # three attempts per feed
    assert len(sleeps) == 2 * len(etl.PODCAST_FEEDS)  # the pause before the second and the third attempt, per feed
    _assert_kept(folder)


@pytest.mark.parametrize("broken", ["raises", "no entries"])
def test_one_failed_feed_does_not_fail_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture, broken: str) -> None:
    """The other feeds are saved: one dead feed is not a dead source.

    A feed that answers with nothing is said so three times and given up with an error, and both lines name the feed by its
    name, as the lines of a failed request do: never by its address (T-418). No warning and no error of the run names one."""
    _previous(root)
    dead_url = etl.PODCAST_FEEDS[FIRST]
    _answer(monkeypatch, _healthy({dead_url: requests.ConnectionError if broken == "raises" else _rss()}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    saved = json.loads(root.joinpath(*FOLDERS, "podcasts_latest.json").read_text(encoding="utf-8"))
    assert len(saved) == len(etl.PODCAST_FEEDS) - 1 and FIRST not in {episode["source"] for episode in saved}
    if broken == "no entries":
        assert _lines(caplog, "WARNING", "No entries found") == [f"No entries found in podcast feed {FIRST}, attempt {attempt}/3" for attempt in (1, 2, 3)]
        assert _lines(caplog, "ERROR", "Giving up") == [f"Giving up on {FIRST} after 3 attempts with no entries"]
    _no_address(caplog)


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """Every feed answers, with nothing in it: tried three times each, as before, and then the run fails instead of exiting 0."""
    folder = _previous(root)
    asked = _answer(monkeypatch, {url: _rss() for url in etl.PODCAST_FEEDS.values()})

    with pytest.raises(RuntimeError, match="Podcasts ETL read nothing"):
        etl.main()

    assert asked == [url for url in etl.PODCAST_FEEDS.values() for _ in range(3)]
    _assert_kept(folder)


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    _answer(monkeypatch, _healthy({}))

    etl.main()

    folder = root.joinpath(*FOLDERS)
    latest = folder / "podcasts_latest.json"
    saved = json.loads(latest.read_text(encoding="utf-8"))
    assert len(saved) == len(etl.PODCAST_FEEDS) == 17  # one episode per feed
    (first, *_) = saved
    link = f"https://example.com/{FIRST}"
    assert first["title"] == f"Episode of {FIRST}" and first["url"] == link and first["source"] == FIRST and first["published_at"] == PUBLISHED
    assert {key: value for key, value in first["metadata"].items() if key != "processed_at"} == {"api_source": "rss", "episode_id": link, "feed_source": etl.PODCAST_FEEDS[FIRST]}
    (dated,) = list(folder.glob("podcasts_2*.json"))
    assert dated.read_bytes() == latest.read_bytes()
    assert (folder / "podcasts_latest.csv").read_bytes() != PREVIOUS and len(list(folder.glob("podcasts_2*.csv"))) == 1


def test_every_feed_is_asked_over_tls() -> None:
    """No feed of the list is plain ``http://``: what a request carries in the clear can be read and changed on the way (T-381).

    The ADHD Experts feed was the last one. Its address answers over TLS, so the module asks it over ``https://``.
    """
    assert [source for source, url in etl.PODCAST_FEEDS.items() if not url.startswith("https://")] == []
    assert etl.PODCAST_FEEDS["ADHDExperts"] == "https://feeds.libsyn.com/44408/rss"


def test_the_stamp_of_the_run_names_the_instant_in_utc_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """``processed_at`` is the instant of the run in UTC (T-390): it was the hour of Madrid, the zone of the container, without a zone."""
    _answer(monkeypatch, _healthy({}))
    monkeypatch.setattr(etl, "datetime", madrid_clock(datetime(2026, 12, 5, 12, 0, tzinfo=UTC)))

    etl.main()

    saved = json.loads(root.joinpath(*FOLDERS, "podcasts_latest.json").read_text(encoding="utf-8"))
    assert {episode["metadata"]["processed_at"] for episode in saved} == {"2026-12-05T12:00:00+00:00"} and len(saved) == len(etl.PODCAST_FEEDS)


MARK = "https://www.example.com/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def test_the_wrapper_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-397: until now the wrapper logged ``{e}`` with ``exc_info=True``, which is the message of the exception and then a traceback
    that ends with it. The message may quote an address. The line names the type alone, and no traceback follows."""
    _answer(monkeypatch, _healthy({}))

    def lost() -> str:
        raise OSError(f"[Errno 2] No such file or directory: {MARK}")

    monkeypatch.setattr(etl, "get_project_root", lost)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(OSError, match="No such file or directory"):
        etl.main()

    (line, *_) = [record for record in caplog.records if record.getMessage().startswith("Error in Podcasts ETL process: ")]
    assert logging.Formatter("%(message)s").format(line) == "Error in Podcasts ETL process: OSError"


def test_the_lines_of_a_feed_that_cannot_be_read_name_the_feed_and_the_type_of_the_error_and_never_an_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The lines of the attempts and of the giving up interpolated the error of the request, and named the feed by its address.
    They name the feed and the type of the error: the message quotes an address."""
    dead_url = etl.PODCAST_FEEDS[FIRST]

    def get(url: str, headers: dict[str, str] | None = None, timeout: int | None = None) -> _Response:
        if url == dead_url:
            raise requests.ConnectionError(MARK)
        (source, *_) = [source for source, feed in etl.PODCAST_FEEDS.items() if feed == url]
        return _Response(_rss(_episode(source)))

    monkeypatch.setattr(etl.requests, "get", get)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    episodes = etl.get_podcast_episodes()

    assert len(episodes) == len(etl.PODCAST_FEEDS) - 1  # the other feeds are read as before
    assert sleeps == [5, 5]
    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == [f"Attempt {attempt}/3 failed for {FIRST}: ConnectionError" for attempt in (1, 2, 3)] + [f"Error fetching podcast feed {FIRST} after 3 attempts: ConnectionError"]
    assert MARK not in "\n".join(record.getMessage() for record in caplog.records)


# ---- T-413: the episodes of a feed that gave none stay in the file ----

FEED_NAMES = list(etl.PODCAST_FEEDS)  # the order of the file: by feed, as the module reads them
OTHERS = FEED_NAMES[1:]  # every feed but the first
READ_TITLES = [f"Episode of {source}" for source in OTHERS]  # what a run reads when the first feed gives none
KEPT = "Kept {} episode{} of {} from the previous file: the feed gave no episode in this run"
NOTHING_KEPT = "Kept nothing of {} from the previous file: the feed gave no episode in this run, and the file held none of its episodes"  # T-438: the previous file held nothing of the feed


def _episode_of_the_file(source: str, number: int, published: str = PUBLISHED) -> dict[str, Any]:
    """An episode as the file holds it: the shape ``process_podcast_episodes`` gives it."""
    link = f"https://example.invalid/{source}/{number}"  # a made-up address: nothing is asked for it
    return {
        "title": f"Episode {number} of {source}",
        "url": link,
        "source": source,
        "published_at": published,
        "metadata": {"api_source": "rss", "processed_at": "2026-12-05T18:06:00+00:00", "episode_id": link, "feed_source": f"https://example.invalid/{source}/feed"},
    }


# What the run before left: three episodes of the first feed (the last one without a date) and one of the second.
SECOND = FEED_NAMES[1]
THE_RUN_BEFORE = [_episode_of_the_file(FIRST, 1), _episode_of_the_file(FIRST, 2, "Wed, 03 Dec 2026 09:00:00 GMT"), _episode_of_the_file(SECOND, 1), _episode_of_the_file(FIRST, 3, "")]
KEPT_TITLES = [f"Episode {number} of {FIRST}" for number in (1, 2, 3)]


def _write_previous(root: Path, episodes: list[dict[str, Any]] | bytes) -> bytes:
    """The ``latest`` file of the run before. Returns its bytes: a run that fails must leave them as they are."""
    path = root.joinpath(*FOLDERS, "podcasts_latest.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(episodes if isinstance(episodes, bytes) else json.dumps(episodes, indent=2, ensure_ascii=False).encode("utf-8"))
    return path.read_bytes()


def _file(root: Path) -> list[dict[str, Any]]:
    """The episodes of the ``latest`` file."""
    return json.loads(root.joinpath(*FOLDERS, "podcasts_latest.json").read_text(encoding="utf-8"))


def _titles(episodes: list[dict[str, Any]]) -> list[str]:
    return [episode["title"] for episode in episodes]


def _lines(caplog: pytest.LogCaptureFixture, level: str, start: str = "") -> list[str]:
    """The lines of the module's logger at ``level`` that begin with ``start``."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelname == level and record.getMessage().startswith(start)]


def _kept_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return _lines(caplog, "WARNING", "Kept ")


def _no_address(caplog: pytest.LogCaptureFixture) -> None:
    """No warning and no error names an address."""
    assert not any("http" in record.getMessage() for record in caplog.records if record.levelname in ("WARNING", "ERROR"))


def test_a_feed_that_cannot_be_read_keeps_its_episodes_of_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """T-413: a feed whose request fails on every attempt left its episodes out of the file until it answered again, and the run ended well.
    They are kept now, as the previous file holds them; the episodes of the feeds that answered are what they answered, each once.

    The file goes by feed, as every run. The dated copy and the latest file are the same bytes, and the CSV copies hold the kept
    episodes too. One warning names the feed and the count; no warning and no error names an address.
    """
    previous = _write_previous(root, THE_RUN_BEFORE)
    _answer(monkeypatch, _healthy({etl.PODCAST_FEEDS[FIRST]: requests.ConnectionError}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    latest = root.joinpath(*FOLDERS, "podcasts_latest.json")
    saved = _file(root)
    assert _titles(saved) == KEPT_TITLES + READ_TITLES
    assert saved[:3] == [episode for episode in THE_RUN_BEFORE if episode["source"] == FIRST]  # as they were, dates and all
    assert latest.read_bytes() != previous
    (dated,) = list(latest.parent.glob("podcasts_2*.json"))
    assert dated.read_bytes() == latest.read_bytes()
    for name in ("podcasts_latest.csv", dated.with_suffix(".csv").name):
        rows = list(csv.DictReader(io.StringIO(root.joinpath(*FOLDERS, name).read_text(encoding="utf-8"))))
        assert _titles(rows) == KEPT_TITLES + READ_TITLES, name
    assert _kept_lines(caplog) == [KEPT.format(3, "s", FIRST)]
    assert _lines(caplog, "ERROR") == [f"Error fetching podcast feed {FIRST} after 3 attempts: ConnectionError"]  # the line that says the feed failed, as it was
    _no_address(caplog)


def test_a_feed_that_answers_with_nothing_keeps_its_episodes_of_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """The module asks again for a feed that answers with nothing, and gives up with an error, as for a feed whose request fails: it gave
    no episode either. Its episodes of the previous file are kept the same way."""
    _write_previous(root, THE_RUN_BEFORE)
    asked = _answer(monkeypatch, _healthy({etl.PODCAST_FEEDS[FIRST]: _rss()}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert asked.count(etl.PODCAST_FEEDS[FIRST]) == 3 and sleeps == [5, 5]  # asked three times, as before
    assert _titles(_file(root)) == KEPT_TITLES + READ_TITLES
    assert _kept_lines(caplog) == [KEPT.format(3, "s", FIRST)]
    _no_address(caplog)


def test_the_kept_episodes_take_the_place_of_their_feed_in_the_order_of_the_feeds(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """The file goes by feed, in the order of ``PODCAST_FEEDS``, as every run: the kept episodes are where the feed that gave none would be."""
    middle = FEED_NAMES[2]
    _write_previous(root, [_episode_of_the_file(middle, 1), _episode_of_the_file(middle, 2)])
    _answer(monkeypatch, _healthy({etl.PODCAST_FEEDS[middle]: requests.ConnectionError}))

    etl.main()

    assert _titles(_file(root)) == [f"Episode of {source}" for source in FEED_NAMES[:2]] + [f"Episode 1 of {middle}", f"Episode 2 of {middle}"] + [f"Episode of {source}" for source in FEED_NAMES[3:]]


@pytest.mark.parametrize("broken", ["raises", "no entries"], ids=["no feed can be read", "no feed gives an episode"])
def test_a_run_that_reads_nothing_fails_and_the_previous_files_stay_however_much_they_could_give(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture, broken: str) -> None:
    """A run that reads nothing is a failed one, as before (T-362 / T-363). The previous file holds episodes here, enough to write a file
    from: they are not written as a run of their own. The run ends with an error, the previous files stay as they were, there is no dated
    copy, and no line says that episodes were kept."""
    previous_json = _write_previous(root, THE_RUN_BEFORE)
    previous_csv = b'title,url,source\r\n"an episode of yesterday",x,y\r\n'
    root.joinpath(*FOLDERS, "podcasts_latest.csv").write_bytes(previous_csv)
    _answer(monkeypatch, dict.fromkeys(etl.PODCAST_FEEDS.values(), requests.ConnectionError if broken == "raises" else _rss()))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Podcasts ETL read nothing"):
        etl.main()

    folder = root.joinpath(*FOLDERS)
    assert (folder / "podcasts_latest.json").read_bytes() == previous_json and (folder / "podcasts_latest.csv").read_bytes() == previous_csv
    assert sorted(path.name for path in folder.iterdir()) == ["podcasts_latest.csv", "podcasts_latest.json"]
    assert _kept_lines(caplog) == []


def test_a_first_run_with_a_feed_that_cannot_be_read_writes_what_it_read_and_says_it(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """No previous file: there is nothing to keep. The run ends well with what it read, and the warning says that nothing was kept, why the feed gave nothing, and that
    the previous file held none of its episodes (T-438)."""
    _answer(monkeypatch, _healthy({etl.PODCAST_FEEDS[FIRST]: requests.ConnectionError}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert _titles(_file(root)) == READ_TITLES
    assert _kept_lines(caplog) == [NOTHING_KEPT.format(FIRST)]


def test_a_run_where_every_feed_answers_writes_what_it_read_without_a_line_of_warning(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The previous file holds episodes of two feeds: the file of this run is what the feeds answered, each episode once."""
    _write_previous(root, THE_RUN_BEFORE)
    _answer(monkeypatch, _healthy({}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert _titles(_file(root)) == [f"Episode of {source}" for source in FEED_NAMES]
    assert _lines(caplog, "WARNING") == []


def test_the_episodes_kept_by_a_run_are_in_the_next_one_once_and_are_gone_when_the_feed_answers_again(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """Run after run while a feed is down, and the run when it answers again. Its episodes are in every file once, with the dates they had:
    nothing is carried from a file into the next one twice, and what the feed answers replaces what was kept for it."""
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    _answer(monkeypatch, _healthy({}))
    etl.main()
    its = [episode for episode in _file(root) if episode["source"] == FIRST]

    for _ in range(2):  # the first feed is down in two runs one after the other
        _answer(monkeypatch, _healthy({etl.PODCAST_FEEDS[FIRST]: requests.ConnectionError}))
        etl.main()
        saved = _file(root)
        assert _titles(saved) == [f"Episode of {FIRST}"] + READ_TITLES
        assert [episode for episode in saved if episode["source"] == FIRST] == its

    assert _kept_lines(caplog) == [KEPT.format(1, "", FIRST)] * 2  # one line per run
    _answer(monkeypatch, _healthy({}))
    etl.main()
    assert _titles(_file(root)) == [f"Episode of {source}" for source in FEED_NAMES]  # what the feed answers replaces what was kept for it
    assert len(_kept_lines(caplog)) == 2  # the run where every feed answers says nothing of kept episodes


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as refused:
        json.loads(text)
    return str(refused.value)


@pytest.mark.parametrize(
    ("previous", "way"),
    [
        (b'[{"title": "half of an episode"', "cut"),  # the file of a write that failed before T-391, or of a restore cut short
        (b'{"episodes": []}', "shape"),  # JSON, and not the shape of the file
        (json.dumps([_episode_of_the_file(FIRST, 1), "a line of text", None, 3]).encode("utf-8"), "record"),  # a list with a record of another kind among the rest
    ],
    ids=["not JSON", "not a list", "a record of another kind"],
)
def test_a_previous_file_that_cannot_be_read_whole_ends_the_run_with_error_and_leaves_every_file_as_it_is(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture, previous: bytes, way: str) -> None:
    """T-496. The previous file is read to keep episodes from it. Until 2026-12-09 one that could not be read gave none, a warning said so, and the run went on with
    what it read: the episodes of a feed that is down went out of the file until it answered again, and an entry that was no episode among the others was
    passed over. The reading ends with ``ETLError`` before anything is written: the helper says how in one line at ERROR, the wrapper of the script says the
    type and raises it, the file stays as it is, and no dated copy appears."""
    was = _write_previous(root, previous)
    folder = root.joinpath(*FOLDERS)
    names = sorted(path.name for path in folder.iterdir())
    _answer(monkeypatch, _healthy({etl.PODCAST_FEEDS[FIRST]: requests.ConnectionError}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(ETLError) as caught:
        etl.main()

    how = f"JSONDecodeError: {_what_the_decoder_says(previous.decode('utf-8'))}" if way == "cut" else "ValueError: the file holds no list of episodes"
    reason = f"The file of the run before could not be read whole ({how}): the run ends here and leaves the file as it is"
    assert error_text(caught.value) == f"ETLError: {reason}"
    assert _kept_lines(caplog) == []  # no feed says that nothing was kept: the reading ended first
    assert _lines(caplog, "ERROR")[-2:] == [reason, "Error in Podcasts ETL process: ETLError"]  # after the lines of the feed that is down
    assert (folder / "podcasts_latest.json").read_bytes() == was == previous
    assert sorted(path.name for path in folder.iterdir()) == names


# ---- T-438: a feed of which the previous file holds nothing keeps nothing, and the line says that there was nothing to keep ----


def test_a_feed_of_which_the_previous_file_holds_nothing_keeps_nothing_and_says_that_there_was_nothing_to_keep(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """A feed of which the previous file holds no episode: a program added to the list after that file was written. Nothing is kept, and the warning says so.
    Until T-438 it said that zero episodes were kept, as it does for a first run, where there is no file at all: it did not say that there was nothing to keep."""
    _write_previous(root, [_episode_of_the_file(SECOND, 1)])
    _answer(monkeypatch, _healthy({etl.PODCAST_FEEDS[FIRST]: requests.ConnectionError}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert _titles(_file(root)) == READ_TITLES  # what the second feed answers replaces its episode of the run before
    assert _kept_lines(caplog) == [NOTHING_KEPT.format(FIRST)]
    _no_address(caplog)


def test_two_feeds_that_gave_none_say_each_its_own_line_when_the_previous_file_knows_one_and_not_the_other(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """One warning per feed, in the order of the feeds, and each says its own thing (T-438): the feed the previous file knows says how many episodes were kept, and the
    other says that none were, because the file held none of it. The first feed cannot be read and the second answers with nothing: both gave no episode."""
    _write_previous(root, [_episode_of_the_file(SECOND, 1)])
    _answer(monkeypatch, _healthy({etl.PODCAST_FEEDS[FIRST]: requests.ConnectionError, etl.PODCAST_FEEDS[SECOND]: _rss()}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert _titles(_file(root)) == [f"Episode 1 of {SECOND}"] + [f"Episode of {source}" for source in FEED_NAMES[2:]]
    assert _kept_lines(caplog) == [NOTHING_KEPT.format(FIRST), KEPT.format(1, "", SECOND)]
    _no_address(caplog)


def test_a_feed_whose_episodes_the_file_holds_under_another_feed_gave_episodes_and_nothing_is_kept_for_it(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """The file holds an episode once however many feeds give it (the rule of the module, as before). A feed whose every episode
    is one the file already holds under another feed gave them: it is not a feed that gave none, and its episodes of the
    previous file are not kept."""
    _write_previous(root, [_episode_of_the_file(SECOND, 9)])
    link = "https://example.invalid/shared/1"  # a made-up address: nothing is asked for it
    shared = f"<item><title>One episode, two feeds</title><link>{link}</link><guid>{link}</guid><pubDate>{PUBLISHED}</pubDate></item>"
    _answer(monkeypatch, _healthy({etl.PODCAST_FEEDS[SECOND]: _rss(shared), etl.PODCAST_FEEDS[FIRST]: _rss(_episode(FIRST), shared)}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert _titles(_file(root)) == [f"Episode of {FIRST}", "One episode, two feeds"] + [f"Episode of {source}" for source in FEED_NAMES[2:]]
    assert _kept_lines(caplog) == []
