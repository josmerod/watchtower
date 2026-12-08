"""The XTeink firmware ETL reads three sources that announce differently (T-133).

Duet and VCodex publish GitHub release feeds; BookFusion Ink publishes a build
index and has no page per build. The fixtures under ``Tests/etl/fixtures/`` are
what each one answered on 2026-11-30, with the notes cut. No network here:
``requests.get`` is replaced, and the one test that runs the ETL as a process
refuses every address before a request leaves.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import feedparser
import pytest
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news import xteink_firmware_etl as etl
from src.watchers.data_freshness_watcher import SOURCE_FILES, assess_freshness

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures"
DUET_FEED = (FIXTURES / "xteink_duet_releases.atom").read_bytes()
VCODEX_FEED = (FIXTURES / "xteink_vcodex_releases.atom").read_bytes()
INK_INDEX = (FIXTURES / "xteink_bookfusion_index.json").read_bytes()
DUET_URL = etl.RELEASE_FEEDS["duet"]["url"]
VCODEX_URL = etl.RELEASE_FEEDS["vcodex"]["url"]
BODIES = {DUET_URL: DUET_FEED, VCODEX_URL: VCODEX_FEED, etl.BUILD_INDEX_URL: INK_INDEX}

NEWEST_FIRST = [
    "bookfusion_ink/20261126.3",
    "vcodex/1.6.5.7-cpr-vcodex",
    "vcodex/1.6.5.6-cpr-vcodex",
    "vcodex/1.6.5.5-cpr-vcodex",
    "duet/v0.1.0-alpha.9",
    "duet/v0.1.0-alpha.8",
    "duet/v0.1.0-alpha.7",
]

# The ETL as a process, with every address refused before a request leaves. The
# project root comes as the argument; the retries are told not to wait.
REFUSING_PROCESS = """
import sys
from pathlib import Path

import requests

import src.etl.news.xteink_firmware_etl as etl
from src.utils.file_system import get_file_system_manager

get_file_system_manager().project_root = Path(sys.argv[1])


def refuse(url, **kwargs):
    raise requests.HTTPError(f"503 Server Error for {url}")


requests.get = refuse
etl._fetch.retry.sleep = lambda seconds: None
etl.main()
"""


def serve(monkeypatch: pytest.MonkeyPatch, *refused: str) -> list[tuple[str, dict[str, str], int]]:
    """Answer every address with its body except ``refused`` (a 503); returns the requests made, with their headers and timeout."""
    made: list[tuple[str, dict[str, str], int]] = []

    def fake(url: str, headers: dict[str, str] | None = None, timeout: int | None = None) -> SimpleNamespace:
        assert headers is not None and timeout is not None
        made.append((url, headers, timeout))
        if url in refused or url not in BODIES:
            raise requests.HTTPError(f"503 Server Error for {url}")
        return SimpleNamespace(content=BODIES[url], raise_for_status=lambda: None)

    monkeypatch.setattr(etl.requests, "get", fake)
    return made


@pytest.fixture()
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Collect the pacing sleeps instead of waiting; the retries of a refused source do not wait either."""
    taken: list[float] = []
    monkeypatch.setattr(etl.time, "sleep", taken.append)
    monkeypatch.setattr(etl._fetch.retry, "sleep", lambda seconds: None)
    return taken


@pytest.fixture()
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A temp project root as the place the ETL writes to."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl, "ensure_directories", lambda folders: None)
    (tmp_path / "data" / "xteink").mkdir(parents=True)
    return tmp_path


# --- GitHub release feeds ---


def test_a_release_keeps_its_tag_its_date_and_its_notes() -> None:
    """Duet's feed: three entries, each dated by its own ``<updated>``, the notes without the headline that repeats the title."""
    records = etl.parse_release_feed(DUET_FEED, "duet")

    assert [record["published"] for record in records] == ["2026-08-05T00:57:25+00:00", "2026-07-31T01:52:05+00:00", "2026-07-30T00:24:18+00:00"]
    assert records[0] == {
        "id": "duet/v0.1.0-alpha.9",
        "firmware": "Duet",
        "version": "v0.1.0-alpha.9",
        "title": "Duet v0.1.0-alpha.9",
        "url": "https://github.com/lauren-alexandra/duet-xteink/releases/tag/v0.1.0-alpha.9",
        "published": "2026-08-05T00:57:25+00:00",
        "summary": "Duet Alpha.9 updates the shared X3/X4 hardware layer to the current FreeInk SDK, adds support for newer display-controller variants and safer power handling, and includes reader fixes developed while testing real books on both devices. It also adds EPUB small-caps rendering, CJK and extended-character fallback through installed SD fonts, a repaired X4 software clock, and transactional typography changes that restore the last working settings if a relayout runs out of memory.",
        "source": "Duet",
        "author": "lauren-alexandra",
    }
    assert all(record["summary"].startswith("Duet Alpha.") for record in records)  # never the title twice
    assert "<" not in records[0]["summary"] and "&lt;" not in records[0]["summary"]
    assert records[2]["author"] == "github-actions[bot]"


def test_vcodex_titles_are_tags_and_its_notes_are_plain_text() -> None:
    """VCodex titles its releases with the bare tag, and its notes are a list of changes with links to issues."""
    (first, *rest) = etl.parse_release_feed(VCODEX_FEED, "vcodex")

    assert (first["title"], first["version"], first["source"], first["author"]) == ("1.6.5.7-cpr-vcodex", "1.6.5.7-cpr-vcodex", "VCodex", "franssjz")
    assert first["published"] == "2026-10-23T13:36:01+00:00"
    assert first["summary"] == "Changes Add optional Stable Page Numbers (EPUB) using CrossInk/Inky x-locations metadata: a fixed whole-book reference total with an approximate current page and safe chapter-page fallback ( #207 ). Enable under Reader > Customise Status Bar; metadata generation is not included. Add Controls > Long Power Button Press > Reading Stats. Back resumes the book; statistics visits do not count as reading time. Sleep remains the default ( #207 )."
    assert [record["published"] for record in rest] == ["2026-10-17T22:20:10+00:00", "2026-10-17T10:13:35+00:00"]  # same day, seconds apart


def test_an_entry_without_a_date_is_dated_by_nothing() -> None:
    """No ``<updated>``: the record stays, undated, so it sorts last instead of passing as new."""
    feed = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Release notes from duet-xteink</title>
  <entry>
    <id>tag:github.com,2008:Repository/1315530277/v0.2.0</id>
    <link rel="alternate" type="text/html" href="https://github.com/lauren-alexandra/duet-xteink/releases/tag/v0.2.0"/>
    <title>Duet &amp; v0.2.0</title>
    <content type="html">&lt;h1&gt;A heading of its own&lt;/h1&gt;&lt;p&gt;Notes without a date.&lt;/p&gt;</content>
    <author><name>someone</name></author>
  </entry>
</feed>"""

    (record,) = etl.parse_release_feed(feed, "duet")

    assert record["published"] == ""
    assert record["title"] == "Duet & v0.2.0"
    assert record["summary"] == "A heading of its own Notes without a date."  # a heading that is not the title stays


@pytest.mark.parametrize(
    "body",
    [
        b'<feed xmlns="http://www.w3.org/2005/Atom"><title>Release notes from duet-xteink</title></feed>',
        b"<!DOCTYPE html><html><body>Sign in to GitHub</body></html>",
    ],
    ids=["empty-feed", "html-page"],
)
def test_an_answer_without_a_release_is_refused(body: bytes) -> None:
    """A feed with no entry, or a page that is not a feed: not a run with fewer records, a refused source."""
    with pytest.raises(ValueError, match="Duet: no release in the answer"):
        etl.parse_release_feed(body, "duet")


def test_long_notes_are_cut_and_a_repeated_title_is_not() -> None:
    notes = "&lt;h1&gt;Duet v9.0.0&lt;/h1&gt;&lt;p&gt;" + "A note that goes on. " * 60 + "&lt;/p&gt;"
    feed = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Duet  v9.0.0</title><updated>2026-09-01T00:00:00Z</updated>
<link href="https://github.com/lauren-alexandra/duet-xteink/releases/tag/v9.0.0"/><content type="html">{notes}</content></entry></feed>""".encode()

    (record,) = etl.parse_release_feed(feed, "duet")

    assert len(record["summary"]) == etl.SUMMARY_MAX_CHARS and record["summary"].endswith("…")
    assert record["summary"].startswith("A note that goes on.")  # the headline went out, whoever spaced the title


# --- T-465: the refusal of an answer without a release says the error of the parser the way T-410 says one ---
# The message of the refusal carried the exception of the parser as text, inside the message of a local error, and the wrapper of the entry point
# writes that message. The message keeps its words and says now what error_text keeps of the error of the parser: its class, and its message only
# when it quotes no address. With no error of the parser, it says what it said. The address here is made up (https://example.invalid/...).
MADE_UP = "https://example.invalid/feeds/xteink/duet/releases.atom"  # made up: the address the error of the parser quotes below; no site answers it
ILL_FORMED = b'<feed xmlns="http://www.w3.org/2005/Atom"><title>Release notes from duet-xteink</title>'  # a feed that is never closed: the strict parser stops on it
WELL_FORMED_WITHOUT_A_RELEASE = b'<feed xmlns="http://www.w3.org/2005/Atom"><title>Release notes from duet-xteink</title></feed>'


def _parser_that_stops_with(monkeypatch: pytest.MonkeyPatch, lost: Exception) -> None:
    """The parser reads the document for real and hands it back as one it stopped on, with ``lost`` as its error, as feedparser does when its
    strict parser gives up."""
    real_parse = feedparser.parse

    def parse(document: bytes) -> feedparser.FeedParserDict:
        parsed = real_parse(document)
        parsed["bozo"] = 1
        parsed["bozo_exception"] = lost
        return parsed

    monkeypatch.setattr(etl.feedparser, "parse", parse)


def test_the_refusal_of_an_answer_without_a_release_names_the_source_and_the_class_of_a_parser_error_whose_message_quotes_an_address(monkeypatch: pytest.MonkeyPatch) -> None:
    """T-465: the message of the refusal carried the text of the parser's exception. It names the source and says the error the way T-410 says one:
    its class, and its message only when it quotes no address. The answer is refused all the same."""
    _parser_that_stops_with(monkeypatch, ValueError(f"could not parse {MADE_UP}"))

    with pytest.raises(ValueError) as refused:
        etl.parse_release_feed(b"", "duet")

    assert str(refused.value) == "Duet: no release in the answer (ValueError)"  # neither the address nor the message
    assert "example.invalid" not in str(refused.value) and "could not parse" not in str(refused.value)


def test_the_refusal_of_an_ill_formed_answer_names_the_source_and_the_class_of_the_error_of_the_parser() -> None:
    """An empty document that is not well-formed: the error of the parser itself quotes no address, and its class and where it stopped are said."""
    with pytest.raises(ValueError) as refused:
        etl.parse_release_feed(ILL_FORMED, "duet")

    assert str(refused.value).startswith("Duet: no release in the answer (SAXParseException: ")


def test_the_refusal_of_an_answer_the_parser_read_without_an_error_says_what_it_said() -> None:
    """A feed that is well-formed and holds no release: the parser left no error, and the message is the one it always was."""
    with pytest.raises(ValueError) as refused:
        etl.parse_release_feed(WELL_FORMED_WITHOUT_A_RELEASE, "duet")

    assert str(refused.value) == "Duet: no release in the answer ()"


# --- The BookFusion Ink index ---


def test_the_index_gives_one_record_its_newest_build_and_the_build_of_every_channel() -> None:
    """The index of 2026-11-30: two builds, the newest on canary and beta only. A build has no page: the record links to the installer."""
    (record,) = etl.parse_build_index(INK_INDEX)

    assert record == {
        "id": "bookfusion_ink/20261126.3",
        "firmware": "BookFusion Ink",
        "version": "20261126.3",
        "title": "BookFusion Ink 20261126.3",
        "url": "https://bookfusion.ink/app.html",
        "published": "2026-11-26T00:00:00+00:00",  # the index dates a build by its day
        "summary": "Newest build of the index (commit 0513665, over the air). Channels: stable 20261118.0 (2026-11-18) · beta 20261126.3 (2026-11-26) · canary 20261126.3 (2026-11-26).",
        "source": "BookFusion Ink",
        "author": "BookFusion",
    }


def test_the_tenth_build_of_a_day_is_newer_than_its_ninth() -> None:
    index = {"builds": [{"version": "20261126.9", "date": "2026-11-26", "channels": ["beta", "nightly"]}, {"version": "20261126.10", "date": "2026-11-26", "channels": ["beta"], "commit": "abc1234", "ota": False}]}

    (record,) = etl.parse_build_index(json.dumps(index).encode())

    assert record["version"] == "20261126.10"
    assert record["summary"] == "Newest build of the index (commit abc1234). Channels: beta 20261126.10 (2026-11-26) · nightly 20261126.9 (2026-11-26)."  # known channels first, no word of over-the-air


def test_an_index_without_a_build_is_refused_and_a_build_without_a_day_is_undated() -> None:
    for body in (b'{"builds": []}', b"<html>Not found</html>", b'{"builds": [{"commit": "abc1234"}]}'):
        with pytest.raises(ValueError, match="BookFusion Ink: no build in the index"):
            etl.parse_build_index(body)

    (record,) = etl.parse_build_index(b'{"builds": [{"version": "soon", "date": "next week", "channels": ["stable"]}]}')

    assert record["published"] == ""
    assert record["title"] == "BookFusion Ink soon"


def test_the_refusal_of_an_index_that_is_no_json_names_the_class_of_the_error_of_the_decoder() -> None:
    """T-483: the message gave what the decoder said, without its class. The class is what tells a page answered in place of
    the index from an index cut short."""
    with pytest.raises(ValueError, match=r"^BookFusion Ink: no build in the index \(JSONDecodeError: ") as refused:
        etl.parse_build_index(b"<html>Not found</html>")

    assert isinstance(refused.value.__cause__, json.JSONDecodeError)  # the error of the decoder stays beneath it


# --- The run ---


def test_a_refused_host_is_asked_four_times_before_it_is_given_up(monkeypatch: pytest.MonkeyPatch, waits: list[float]) -> None:
    """The shared retry policy: one request and three retries, with the scraper's user agent and a timeout."""
    calls = serve(monkeypatch, etl.BUILD_INDEX_URL)

    with pytest.raises(requests.HTTPError, match="503 Server Error"):
        etl._fetch(etl.BUILD_INDEX_URL)

    assert [url for url, _, _ in calls] == [etl.BUILD_INDEX_URL] * 4
    (url, headers, timeout), *_ = calls
    assert url == etl.BUILD_INDEX_URL and timeout == etl.REQUEST_TIMEOUT
    assert headers["User-Agent"] == WATCHTOWER_USER_AGENT


def test_the_run_asks_the_three_sources_in_turn_and_writes_them_newest_first(monkeypatch: pytest.MonkeyPatch, waits: list[float], root: Path) -> None:
    calls = serve(monkeypatch)

    etl.main()

    assert [url for url, _, _ in calls] == [DUET_URL, VCODEX_URL, etl.BUILD_INDEX_URL]
    assert waits == [1.0, 1.0]  # pacing between the requests, none after the last
    written = sorted(path.name for path in (root / "data" / "xteink").iterdir())
    assert written[0].startswith("xteink_firmware_2") and written[1:] == ["xteink_firmware_latest.json"]  # the snapshot and the copy
    records = json.loads((root / "data" / "xteink" / "xteink_firmware_latest.json").read_text(encoding="utf-8"))
    assert [record["id"] for record in records] == NEWEST_FIRST
    assert [record["source"] for record in records] == ["BookFusion Ink", "VCodex", "VCodex", "VCodex", "Duet", "Duet", "Duet"]


def test_a_refused_source_fails_the_run_and_the_previous_file_stays(monkeypatch: pytest.MonkeyPatch, waits: list[float], root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Ink's index refused: the two feeds answered, and still nothing is written: the garden keeps the file of the last good run."""
    previous = root / "data" / "xteink" / "xteink_firmware_latest.json"
    previous.write_text('[{"title": "from the last good run"}]', encoding="utf-8")
    calls = serve(monkeypatch, etl.BUILD_INDEX_URL)

    with pytest.raises(RuntimeError, match="No usable answer from BookFusion Ink; the previous file is kept"):
        etl.main()

    assert [url for url, _, _ in calls] == [DUET_URL, VCODEX_URL, etl.BUILD_INDEX_URL, etl.BUILD_INDEX_URL, etl.BUILD_INDEX_URL, etl.BUILD_INDEX_URL]
    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("Could not read the releases of ")] == ["Could not read the releases of BookFusion Ink: HTTPError"]
    assert sorted(path.name for path in previous.parent.iterdir()) == ["xteink_firmware_latest.json"]
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"title": "from the last good run"}]


MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def test_the_line_of_a_source_that_cannot_be_read_names_the_source_and_the_type_of_the_error_and_never_an_address(monkeypatch: pytest.MonkeyPatch, waits: list[float], root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The line of a source that cannot be read carried its address and the message of the error, which quotes one too. It names the source and the type."""
    serve(monkeypatch, etl.BUILD_INDEX_URL)
    answering = etl.requests.get

    def refusing(url: str, headers: dict[str, str] | None = None, timeout: int | None = None) -> SimpleNamespace:
        if url == etl.BUILD_INDEX_URL:
            raise requests.ConnectionError(MARK)
        return answering(url, headers=headers, timeout=timeout)

    monkeypatch.setattr(etl.requests, "get", refusing)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    records, failed = etl.fetch_firmware_releases()

    assert failed == ["BookFusion Ink"] and {record["source"] for record in records} == {"Duet", "VCodex"}  # the two feeds answered, as before
    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelno == logging.ERROR]
    assert lines == ["Could not read the releases of BookFusion Ink: ConnectionError"]
    assert MARK not in "\n".join(record.getMessage() for record in caplog.records if record.name == etl.logger.name)  # the lines of the retry policy are src/utils/retry.py's


def test_a_run_with_a_refused_source_exits_1(tmp_path: Path) -> None:
    """The orchestrator reads the exit code: a refusal is a failed script, not a SUCCESS that wrote nothing."""
    previous = tmp_path / "data" / "xteink" / "xteink_firmware_latest.json"
    previous.parent.mkdir(parents=True)
    previous.write_text('[{"title": "from the last good run"}]', encoding="utf-8")
    env = {**os.environ, "WATCHTOWER_PROJECT_ROOT": str(tmp_path), "PYTHONIOENCODING": "utf-8"}

    done = subprocess.run([sys.executable, "-c", REFUSING_PROCESS, str(tmp_path)], cwd=REPO_ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)

    assert done.returncode == 1, done.stderr[-800:]
    assert "RuntimeError: No usable answer from Duet, VCodex, BookFusion Ink; the previous file is kept" in done.stderr
    assert sorted(path.name for path in previous.parent.iterdir()) == ["xteink_firmware_latest.json"]
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"title": "from the last good run"}]


# --- Wiring: the orchestrator runs it, the watch reads its file ---


def test_the_orchestrator_runs_it_and_the_watch_reads_its_file() -> None:
    assert '"src/etl/news/xteink_firmware_etl.py"' in (REPO_ROOT / "run_all_etl_orchestrator.py").read_text(encoding="utf-8")
    (entry,) = [entry for entry in SOURCE_FILES if entry["path"] == "xteink/xteink_firmware_latest.json"]

    assert (entry["key"], entry["content_date"], entry["warn_hours"], entry["critical_hours"]) == ("xteink_firmware", "published", 26, 168)


def test_the_watch_dates_the_firmware_file_by_its_newest_release(tmp_path: Path) -> None:
    """A firmware publishes a few times a month: a week-old release is nothing, a month is stale, three months critical."""
    (entry,) = [entry for entry in SOURCE_FILES if entry["key"] == "xteink_firmware"]
    path = tmp_path / entry["path"]
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([{"title": "VCodex 1.6.5.7-cpr-vcodex", "published": "2026-10-23T13:36:01+00:00"}, {"title": "Duet v0.1.0-alpha.6", "published": "2026-07-29T00:00:00+00:00"}]), encoding="utf-8")
    newest = datetime(2026, 10, 23, 13, 36, 1, tzinfo=timezone.utc).timestamp()

    def status(hours_after_newest: float) -> str:
        now = newest + hours_after_newest * 3600
        os.utime(path, (now, now))  # written on this very run: only the release's age decides
        return assess_freshness([entry], data_dir=tmp_path, now=now)["sources"][0]["status"]

    assert (entry["content_warn_hours"], entry["content_critical_hours"]) == (720, 2160)
    assert status(24 * 7) == "fresh"
    assert status(720) == "stale"
    assert status(2160) == "critical"
