"""TLDR (``news_get_tldr``): the feeds are asked for with ``requests`` and read by ``feedparser`` from bytes (T-374).

The module reads its three editions (Tech, AI, Data) and merges them into one file. Until the change ``feedparser.parse``
made the request itself, and it raises for neither an HTTP error nor a connection never made: a dead feed came back as a
feed without entries, which the loop asked for again at once, and nothing held a timeout on the socket. Now a failed
request is logged with its cause (the HTTP status, or the class of the exception: never the address) and is worth another
attempt when it is a connection error, a timeout, a 429 or a 5xx; any other 4xx, and an answer that carries a challenge,
are not. An empty feed is an answer, not a failure: it is asked for once. A feed that stays unread costs that feed alone;
a run fails only when no feed gave an article, and then the previous files are kept (T-362 / T-363). Until the change the
loop never waited: a feed that came back without entries was asked for again at once, three times, whatever the matter.

An edition that gives nothing, because no attempt read it or because it answered with no entry, keeps in the file the stories
the previous file holds of it, in its place, with one warning that names it and the count (T-519): until it, the run wrote
what the other editions answered alone, ended well, and the stories of that edition were gone until it gave some again.

No test touches the network: ``requests.get`` is faked, and the real one refuses every call a test forgets to fake. No test
reads or writes a real ``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import feedparser
import pytest
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news import news_get_tldr as etl
from src.exceptions.etl import ETLError
from src.utils import file_system
from Tests.etl.clocks import madrid_clock

FEEDS = {"tldr.tech/tech": "https://tldr.tech/api/rss/tech", "tldr.tech/ai": "https://tldr.tech/api/rss/ai", "tldr.tech/data": "https://tldr.tech/api/rss/data"}  # what the module asks, in its order
URLS = list(FEEDS.values())
PUBLISHED = "Fri, 05 Dec 2026 09:00:00 GMT"
PREVIOUS = b'[{"title": "yesterday"}]\n'
NAMES = ["tldr_news.json"]
NOTHING = "TLDR ETL read nothing"
PAUSES_PER_DEAD_FEED = [5, 5]  # the pause before the second and the third attempt
PAUSES_AROUND: list[float] = []  # and it adds nothing between two feeds
CHALLENGE_HEADERS = {"cf-mitigated": "challenge", "Content-Type": "text/html"}
CHALLENGE_PAGE = b"<html><head><title>Just a moment...</title></head><body></body></html>"
# What the connection does when it fails: refused, cut while the answer is read, never answered. Each one raises its own class.
CONNECTION_FAILURES = [requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError]
# What no attempt can mend: the address is wrong, the answer cannot be decoded.
HOPELESS_REQUESTS = [requests.exceptions.TooManyRedirects, requests.exceptions.InvalidURL, requests.exceptions.ContentDecodingError]


def label(url: str) -> str:
    """What names the feed in the log of the module: its edition."""
    return next(name for name, address in FEEDS.items() if address == url)


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed: one ``<item>`` per argument, and a channel with nothing when there is none."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>TLDR</title><link>https://tldr.tech/</link><description>newsletter</description>' + "".join(items) + "</channel></rss>"
    ).encode()


def _item(title: str, link: str, published: str = PUBLISHED, summary: str = "A summary") -> str:
    return f'<item><title>{title}</title><link>{link}</link><guid isPermaLink="false">{link}</guid><pubDate>{published}</pubDate><description>{summary}</description></item>'


# Three editions in a known order. The first declares no encoding, so the character set comes from the answer's Content-Type,
# and its first link is relative, so it is completed from where the document came from. The last repeats a story of the
# second under another title: the module keeps a story once, under the first edition that gave it.
DOCUMENTS_TEXT = (
    (
        '<?xml version="1.0"?>\n<rss version="2.0">\n<channel>\n  <title>TLDR Tech</title>\n  <link>https://tldr.tech/</link>\n  <description>newsletter</description>\n'
        '  <item><title>Third: café &amp; code</title><link>/a-story/third</link><guid isPermaLink="false">t-3</guid><pubDate>Fri, 04 Dec 2026 17:30:00 +0000</pubDate><description>&lt;p&gt;Body &lt;b&gt;three&lt;/b&gt;&lt;/p&gt;</description></item>\n'
        '  <item><title>Second: una ni&#241;a</title><link>https://tldr.tech/a-story/second</link><guid isPermaLink="false">t-2</guid><pubDate>Thu, 03 Dec 2026 09:00:00 GMT</pubDate><description>Body two</description></item>\n'
        "</channel>\n</rss>\n"
    ),
    (
        '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0">\n<channel>\n  <title>TLDR AI</title>\n  <link>https://tldr.tech/</link>\n  <description>newsletter</description>\n'
        '  <item><title>A story of both</title><link>https://tldr.tech/a-story/both</link><guid isPermaLink="false">ai-1</guid><pubDate>Wed, 02 Dec 2026 23:15:00 +0100</pubDate><description>Body of both</description></item>\n'
        "</channel>\n</rss>\n"
    ),
    (
        '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0">\n<channel>\n  <title>TLDR Data</title>\n  <link>https://tldr.tech/</link>\n  <description>newsletter</description>\n'
        '  <item><title>The same story, named another way</title><link>https://tldr.tech/a-story/both</link><guid isPermaLink="false">d-1</guid><pubDate>Wed, 02 Dec 2026 20:00:00 +0000</pubDate><description>Body of both, again</description></item>\n'
        '  <item><title>First</title><link>https://tldr.tech/a-story/first</link><guid isPermaLink="false">d-2</guid><pubDate>Tue, 01 Dec 2026 08:00:00 -0500</pubDate><description>Body one</description></item>\n'
        "</channel>\n</rss>\n"
    ),
)


class _Answer:
    """What ``requests.get`` hands back: a status, the document in bytes and the headers of the answer."""

    def __init__(self, content: bytes = b"", status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self.content = content
        self.headers = dict(headers) if headers is not None else {"Content-Type": "application/rss+xml; charset=utf-8"}
        self.url = ""  # the address asked, as requests fills it


DOCUMENTS = {url: _Answer(text.encode()) for url, text in zip(URLS, DOCUMENTS_TEXT, strict=True)}  # what each edition answers
DEFAULT = _Answer(_rss())  # a feed without entries
DEAD: set[str] = set()  # for ``capture.py``: the addresses its fake server refuses


def records(root: Path) -> list[list[Any]]:
    """What a run saves for the documents above, in the shape of ``saved``."""
    etl.main()
    return saved(root)


GOLDEN = [
    ["Third: café & code", "https://tldr.tech/a-story/third", "Fri, 04 Dec 2026 17:30:00 +0000", "tldr.tech/tech", "<p>Body <b>three</b></p>"],
    ["Second: una niña", "https://tldr.tech/a-story/second", "Thu, 03 Dec 2026 09:00:00 GMT", "tldr.tech/tech", "Body two"],
    ["A story of both", "https://tldr.tech/a-story/both", "Wed, 02 Dec 2026 23:15:00 +0100", "tldr.tech/ai", "Body of both"],
    ["First", "https://tldr.tech/a-story/first", "Tue, 01 Dec 2026 08:00:00 -0500", "tldr.tech/data", "Body one"],
]  # captured on the unchanged module, through feedparser's own fetch, before T-374
# Until T-519 a run whose first feed was dead saved the last two rows alone, and a golden of its own pinned that loss: the stories of the dead
# edition went out of the file until it answered again. They are kept from the previous file now, and a run with a dead first feed saves GOLDEN.


def _serve(monkeypatch: pytest.MonkeyPatch, default: _Answer | Exception, **answers: Any) -> list[dict[str, Any]]:
    """Make ``requests.get`` answer every address with ``default``, except the addresses in ``answers``.

    An answer is a status with its document (``_Answer``) or an exception to raise; a list of them is used one per call, the
    last one repeating. Returns the calls, in order: an address the retry loop tries again appears once per attempt.
    """
    calls: list[dict[str, Any]] = []

    def get(url: str, **kwargs: Any) -> _Answer:
        calls.append({"url": url, **kwargs})
        answer = answers.get(url, default)
        if isinstance(answer, list):
            answer = answer[min(len([call for call in calls if call["url"] == url]), len(answer)) - 1]
        if isinstance(answer, Exception):
            raise answer
        answer.url = url
        return answer

    monkeypatch.setattr(etl.requests, "get", get)
    return calls


def _assert_no_address(records: list[logging.LogRecord]) -> None:
    """No warning and no error of the run names the address: the host and the cause, never more."""
    assert all("http" not in record.getMessage() for record in records if record.levelname in ("WARNING", "ERROR"))


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the TLDR tests never touch the network")

    monkeypatch.setattr(requests, "get", refused)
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


def _previous(root: Path) -> Path:
    """The file of the last good run. A failed run must leave it as it is."""
    folder = root / "data" / "tldr"
    folder.mkdir(parents=True)
    for name in NAMES:
        (folder / name).write_bytes(PREVIOUS)
    return folder


def _assert_kept(folder: Path) -> None:
    assert sorted(path.name for path in folder.iterdir()) == NAMES
    for name in NAMES:
        assert (folder / name).read_bytes() == PREVIOUS


def saved(root: Path) -> list[list[Any]]:
    """The articles of the run, in the shape of ``records``."""
    return [[article["title"], article["url"], article["published_at"], article["source"], article["summary"]] for article in json.loads((root / "data" / "tldr" / "tldr_news.json").read_text(encoding="utf-8"))]


def _good_run_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> bytes:
    """The file a run leaves where every edition answered ``DOCUMENTS``: what the next run keeps of an edition that gives nothing. Returns its bytes."""
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)
    etl.main()
    return (root / "data" / "tldr" / "tldr_news.json").read_bytes()


def _assert_kept_of(root: Path, before: bytes, edition: str) -> None:
    """The file of the run holds the articles ``before`` held of ``edition``, every field as it was, and is otherwise the file of a good run."""
    now = json.loads((root / "data" / "tldr" / "tldr_news.json").read_text(encoding="utf-8"))
    assert [article for article in now if article["source"] == edition] == [article for article in json.loads(before) if article["source"] == edition]  # as they were, dates and metadata all
    assert saved(root) == GOLDEN  # the kept stories in the place of their edition, then what the others answered


def _kept_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The lines of the module's logger that say what was kept of an edition that gave nothing."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.getMessage().startswith("Kept ")]


def test_good_feeds_are_saved_as_the_records_of_before(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """Same titles, links, dates, editions, summaries and order in the file as while feedparser fetched the feeds itself (T-374)."""
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    etl.main()

    assert saved(root) == GOLDEN
    articles = json.loads((root / "data" / "tldr" / "tldr_news.json").read_text(encoding="utf-8"))
    assert all(set(article) == {"title", "url", "published_at", "source", "summary", "metadata"} and article["metadata"]["api_source"] == "tldr_rss" for article in articles)
    folder = root / "data" / "tldr"
    assert sorted(path.name for path in folder.iterdir()) == NAMES
    assert sleeps == []  # a healthy run never waits


def test_the_request_carries_the_user_agent_of_watchtower(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The name Watchtower asks under (T-336; T-396), the other headers as feedparser made them, and a timeout on the socket: there was none."""
    calls = _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    etl.main()

    assert [call["url"] for call in calls] == URLS
    for call in calls:
        assert call["headers"] == {"User-Agent": WATCHTOWER_USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}
        assert call["timeout"] == 30


DEAD_MESSAGE = "HTTPSConnectionPool(host='feeds.example', port=443): Max retries exceeded with url: /feed"  # what a failure of the library quotes: the address, in full


def _dead(status: int) -> _Answer:
    """An answer that refuses the feed with ``status``."""
    return _Answer(b"<html><body>no</body></html>", status, {"Content-Type": "text/html"})


def _every_failure(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The lines of the run that name a failed feed."""
    return [record.getMessage() for record in caplog.records if "Error fetching" in record.getMessage()]


@pytest.mark.parametrize("error", CONNECTION_FAILURES)
def test_a_connection_failure_on_every_feed_is_tried_three_times_each_and_ends_the_run(
    monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], error: type[Exception]
) -> None:
    """Refused, cut or never answered on every feed: three attempts each, the class of the failure in the log, and the run fails."""
    folder = _previous(root)
    calls = _serve(monkeypatch, error(DEAD_MESSAGE))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == [url for url in URLS for _ in range(3)]  # three attempts per feed, each feed in its turn
    assert sleeps == (PAUSES_PER_DEAD_FEED + PAUSES_AROUND) * len(URLS)
    for url in URLS:  # the cause of every feed: the class, never the message, which quotes the address
        assert f"Error fetching {label(url)} after 3 attempts: {error.__name__}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_connection_failure_on_one_feed_costs_that_feed_alone(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The first feed fails three times and the others are read: the cause is in the log, and the run saves the rest, with the stories the first feed
    had in the previous file kept in their place (T-519: until it, the file went without them)."""
    dead, *rest = URLS
    before = _good_run_before(monkeypatch, root)
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {dead: requests.exceptions.ConnectionError("the wire was cut")}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == [dead] * 3 + rest
    assert sleeps == PAUSES_PER_DEAD_FEED + PAUSES_AROUND * len(URLS)
    assert _every_failure(caplog) == [f"Error fetching {label(dead)} after 3 attempts: ConnectionError"]  # the dead feed alone
    _assert_no_address(caplog.records)
    _assert_kept_of(root, before, label(dead))
    assert _kept_lines(caplog) == [f"Kept 2 articles of {label(dead)} from the previous file: the feed could not be read in this run"]


@pytest.mark.parametrize("status", [403, 404])
def test_a_refusal_on_every_feed_ends_the_run_with_the_causes_in_the_log(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    """HTTP 403 or 404 on every feed: each address once, every cause in the log, the run ends with an error and the previous files are kept."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _dead(status))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == URLS  # each address once: any other 4xx is not tried again
    assert sleeps == PAUSES_AROUND * len(URLS)
    for url in URLS:
        assert f"Error fetching {label(url)} after 1 attempt: HTTP {status}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


@pytest.mark.parametrize("status", [403, 404])
def test_a_refusal_on_one_feed_costs_that_feed_alone(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    """The first feed refuses and the others are read: the cause is in the log, and the run saves the rest, with the stories the first feed had in
    the previous file kept in their place (T-519: until it, the file went without them)."""
    dead, *rest = URLS
    before = _good_run_before(monkeypatch, root)
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {dead: _dead(status)}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == [dead, *rest]  # asked once, then on to the next feed
    assert sleeps == PAUSES_AROUND * len(URLS)
    assert _every_failure(caplog) == [f"Error fetching {label(dead)} after 1 attempt: HTTP {status}"]
    _assert_no_address(caplog.records)
    _assert_kept_of(root, before, label(dead))
    assert _kept_lines(caplog) == [f"Kept 2 articles of {label(dead)} from the previous file: the feed could not be read in this run"]


@pytest.mark.parametrize("status", [500, 429])
def test_a_server_error_or_a_rate_limit_on_every_feed_is_tried_three_times_each_and_ends_the_run(
    monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int
) -> None:
    folder = _previous(root)
    calls = _serve(monkeypatch, _dead(status))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == [url for url in URLS for _ in range(3)]  # a 5xx and a 429 are tried again
    assert sleeps == (PAUSES_PER_DEAD_FEED + PAUSES_AROUND) * len(URLS)
    for url in URLS:
        assert f"Error fetching {label(url)} after 3 attempts: HTTP {status}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


@pytest.mark.parametrize("status", [429, 503])
def test_a_rate_limit_or_an_error_behind_a_challenge_is_not_tried_again(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    """The status alone would be tried again; Cloudflare's header says a plain client will never pass."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(b"", status, CHALLENGE_HEADERS))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == URLS and sleeps == PAUSES_AROUND * len(URLS)
    for url in URLS:
        assert f"Error fetching {label(url)} after 1 attempt: HTTP {status}, Cloudflare challenge" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_challenge_page_with_status_200_on_every_feed_ends_the_run_and_names_the_cause(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """Until the change such a page was a feed without entries: "the ETL read nothing" said nothing of the challenge."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(CHALLENGE_PAGE, 200, {"Content-Type": "text/html"}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == URLS and sleeps == PAUSES_AROUND * len(URLS)
    for url in URLS:
        assert f"Error fetching {label(url)} after 1 attempt: HTTP 200, Cloudflare challenge" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


@pytest.mark.parametrize("error", HOPELESS_REQUESTS)
def test_a_request_no_attempt_can_mend_is_asked_once_on_every_feed_and_ends_the_run(
    monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], error: type[Exception]
) -> None:
    folder = _previous(root)
    calls = _serve(monkeypatch, error("the address leads in circles"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == URLS and sleeps == PAUSES_AROUND * len(URLS)
    for url in URLS:
        assert f"Error fetching {label(url)} after 1 attempt: {error.__name__}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_feeds_without_entries_fail_the_run_and_keep_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """Every feed answered, with nothing in it: an empty answer is not tried again, and a run that reads nothing is no success."""
    folder = _previous(root)
    calls = _serve(monkeypatch, DEFAULT)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == URLS and sleeps == PAUSES_AROUND * len(URLS)  # one request per feed: nothing to try again
    _assert_kept(folder)


def test_a_feed_without_entries_costs_that_feed_alone(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The first feed is empty: asked once, with no pause of a retry, and the run saves the rest, with the stories the first feed had in the previous
    file kept in their place (T-519: until it, the file went without them)."""
    empty, *_ = URLS
    before = _good_run_before(monkeypatch, root)
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {empty: DEFAULT}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == URLS  # the empty feed too is asked once, like the others
    assert sleeps == PAUSES_AROUND * len(URLS)
    assert _every_failure(caplog) == []  # an empty feed is not a failed request
    _assert_kept_of(root, before, label(empty))
    assert _kept_lines(caplog) == [f"Kept 2 articles of {label(empty)} from the previous file: the feed gave no article in this run"]


@pytest.mark.parametrize("broken", ["raises", "no entries"])
def test_one_failed_feed_does_not_fail_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], broken: str) -> None:
    """The healthy editions are saved: one dead feed is not a dead source."""
    edition, dead_url = next(iter(FEEDS.items()))
    answers: dict[str, Any] = {url: _Answer(_rss(_item(f"A story of {name}", f"https://tldr.tech/{name}/a-story"))) for name, url in FEEDS.items()}
    answers[dead_url] = requests.exceptions.ConnectionError("the wire was cut") if broken == "raises" else _Answer(_rss())
    _serve(monkeypatch, DEFAULT, **answers)

    etl.main()

    articles = json.loads((root / "data" / "tldr" / "tldr_news.json").read_text(encoding="utf-8"))
    assert [article["source"] for article in articles] == [name for name in FEEDS if name != edition]


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    _serve(monkeypatch, DEFAULT, **{url: _Answer(_rss(_item(f"A story of {edition}", f"https://tldr.tech/{edition}/a-story"))) for edition, url in FEEDS.items()})

    etl.main()

    folder = root / "data" / "tldr"
    latest = folder / "tldr_news.json"
    saved_articles = json.loads(latest.read_text(encoding="utf-8"))
    (first, *_) = saved_articles
    edition = next(iter(FEEDS))
    assert len(saved_articles) == len(FEEDS) == 3  # one story per edition
    assert {key: value for key, value in first.items() if key != "metadata"} == {
        "title": f"A story of {edition}",
        "url": f"https://tldr.tech/{edition}/a-story",
        "published_at": PUBLISHED,
        "source": edition,
        "summary": "A summary",
    }
    assert set(first["metadata"]) == {"api_source", "processed_at"} and first["metadata"]["api_source"] == "tldr_rss"
    assert sorted(path.name for path in folder.iterdir()) == NAMES


def test_the_stamp_of_the_run_names_the_instant_in_utc_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """``processed_at`` is the instant of the run in UTC (T-390): it was the hour of Madrid, the zone of the container, without a zone."""
    _serve(monkeypatch, DEFAULT, **{url: _Answer(_rss(_item(f"A story of {edition}", f"https://tldr.tech/{edition}/a-story"))) for edition, url in FEEDS.items()})
    monkeypatch.setattr(etl, "datetime", madrid_clock(datetime(2026, 12, 5, 12, 0, tzinfo=UTC)))

    etl.main()

    saved = json.loads((root / "data" / "tldr" / "tldr_news.json").read_text(encoding="utf-8"))
    assert [article["metadata"]["processed_at"] for article in saved] == ["2026-12-05T12:00:00+00:00"] * len(FEEDS)


def test_a_feed_whose_first_entry_is_titled_just_a_moment_is_read(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """No title says a challenge (T-392): an answer that is a feed, by its status and its content type, is read. Until now the first
    4,000 bytes of the document were searched for "<title>Just a moment", and a feed whose channel or first entry began so was
    refused as Cloudflare's interstitial: every edition was, and the run read nothing."""
    _serve(monkeypatch, _Answer(_rss(_item("Just a moment of quiet among the headlines", "https://www.example.com/a/quiet-moment"), _item("A story", "https://www.example.com/a/story"))))

    etl.main()

    assert {record[0] for record in saved(root)} == {"Just a moment of quiet among the headlines", "A story"}
    assert sleeps == []  # nothing to try again: every edition was read at the first attempt


MARK = "https://www.example.com/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def test_the_wrapper_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-397: until now the wrapper logged ``{e!s}`` with ``exc_info=True``, which is the message of the exception and then a traceback
    that ends with it. The message may quote an address. The line names the type alone, and no traceback follows."""
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    def lost() -> str:
        raise OSError(f"[Errno 2] No such file or directory: {MARK}")

    monkeypatch.setattr(etl, "get_project_root", lost)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(OSError, match="No such file or directory"):
        etl.main()

    (line, *_) = [record for record in caplog.records if record.getMessage().startswith("Error in tldr.tech ETL process: ")]
    assert logging.Formatter("%(message)s").format(line) == "Error in tldr.tech ETL process: OSError"


class _Unreadable:
    """An entry no reader can look at: every lookup raises, with the address in the message."""

    def __getattr__(self, name: str) -> Any:
        raise TypeError(MARK)


def test_the_line_of_an_entry_that_cannot_be_parsed_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """An entry the reader cannot look at is left out, as before. The line that says so interpolated the error."""
    feed = feedparser.parse(_rss(_item("A story", "https://example.test/2026/12/a-story")))
    feed.entries = [_Unreadable()]
    monkeypatch.setattr(etl, "_fetch_feed", lambda *args, **kwargs: feed)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl.get_tldr_articles() == []

    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == [f"Error parsing entry from {name}: TypeError" for name in FEEDS]  # once per edition: each one gave that entry
    assert MARK not in "\n".join(record.getMessage() for record in caplog.records)


# --- A feed is named by its name, never by its address (T-446) ---

MADE_UP = "https://example.invalid/api/rss/{edition}"  # made up: the three editions are put under it below; no site answers it


def test_the_line_of_a_feed_without_entries_names_the_edition_and_never_its_address(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """T-446: the line interpolated the address of the feed. It names the edition by its key in the table of the module, as every other line of the module does."""
    for edition in etl.FEEDS:
        monkeypatch.setitem(etl.FEEDS, edition, MADE_UP.format(edition=edition))
    empty, *rest = list(etl.FEEDS.values())
    documents = {url: _Answer(_rss(_item(f"A story of {edition}", f"https://tldr.tech/{edition}/a-story"))) for edition, url in etl.FEEDS.items()}
    calls = _serve(monkeypatch, DEFAULT, **(documents | {empty: _Answer(_rss())}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == [empty, *rest]
    assert [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelno == logging.WARNING] == [
        "No entries in tldr.tech/tech",
        f"Kept nothing of tldr.tech/tech from the previous file: {etl.GAVE_NO_ARTICLE}, and the file held none of its articles",  # T-519: no file of a run before, so nothing to keep
    ]
    assert "example.invalid" not in caplog.text
    assert [row[3] for row in saved(root)] == list(etl.FEEDS)[1:]  # the edition of each story: the other editions are saved, as before
    assert sleeps == []


# --- The stories of an edition that gave nothing stay in the file (T-519) ---

DEAD_EDITION = label(URLS[0])
GIVES_NOTHING = [  # the two ways an edition gives nothing in a run, and the words that end its warning
    pytest.param(requests.exceptions.ConnectionError("the wire was cut"), "the feed could not be read in this run", id="cannot-be-read"),
    pytest.param(DEFAULT, "the feed gave no article in this run", id="answers-with-no-article"),
]
LATEST = Path("data") / "tldr" / "tldr_news.json"


@pytest.mark.parametrize(("gives", "ending"), GIVES_NOTHING)
def test_a_first_run_with_an_edition_that_gives_nothing_saves_the_others_and_says_that_nothing_was_kept(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, gives: Any, ending: str) -> None:
    """No file of a run before: there is nothing to keep. The run ends well with what it read, and the warning says that nothing was kept, why the
    edition gave nothing, and that the previous file held none of its stories (T-438)."""
    _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {URLS[0]: gives}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert saved(root) == GOLDEN[2:]
    assert _kept_lines(caplog) == [f"Kept nothing of {DEAD_EDITION} from the previous file: {ending}, and the file held none of its articles"]


def test_a_run_where_every_edition_answers_saves_what_it_read_and_carries_nothing_of_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The previous file holds a story the run does not get again: it is not carried into the file of the run, which holds what the editions answered, and no line speaks of kept stories."""
    _good_run_before(monkeypatch, root)
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {URLS[0]: _Answer(_rss(_item("Second: una niña", "https://tldr.tech/a-story/second", "Thu, 03 Dec 2026 09:00:00 GMT", "Body two")))}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert saved(root) == GOLDEN[1:]
    assert _kept_lines(caplog) == []
    assert [call["url"] for call in calls] == URLS


def test_a_run_where_no_edition_gives_a_story_fails_and_the_file_of_the_last_good_run_stays(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """What was read alone decides whether the run fails (T-432). The previous file holds stories of every edition, enough to write a file from: they are not
    written as a run of their own, and no line says that stories were kept."""
    before = _good_run_before(monkeypatch, root)
    calls = _serve(monkeypatch, DEFAULT)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match=NOTHING):
        etl.main()

    assert [call["url"] for call in calls] == URLS
    assert (root / LATEST).read_bytes() == before
    assert [path.name for path in (root / LATEST).parent.iterdir()] == NAMES
    assert _kept_lines(caplog) == []


def test_the_stories_kept_by_a_run_are_in_the_next_one_once_while_the_edition_stays_dead(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Run after run while an edition gives nothing: its kept stories are in every file once, as they were in the file of the good run."""
    before = _good_run_before(monkeypatch, root)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    for _ in range(2):
        _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {URLS[0]: requests.exceptions.ConnectionError("the wire was cut")}))
        etl.main()
        _assert_kept_of(root, before, DEAD_EDITION)

    assert _kept_lines(caplog) == [f"Kept 2 articles of {DEAD_EDITION} from the previous file: the feed could not be read in this run"] * 2  # one line per run


def test_a_kept_story_that_an_edition_of_the_run_gives_again_is_left_out(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The run before got a story from the AI edition. In this run that edition is dead and the Data edition gives the same story under another title:
    it stays in the file once, under the edition that gave it in this run, and the warning says that nothing was kept of AI because the run gives
    again the one article the file held of it."""
    _good_run_before(monkeypatch, root)
    _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {URLS[1]: requests.exceptions.ConnectionError("the wire was cut")}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert saved(root) == [*GOLDEN[:2], ["The same story, named another way", "https://tldr.tech/a-story/both", "Wed, 02 Dec 2026 20:00:00 +0000", "tldr.tech/data", "Body of both, again"], GOLDEN[3]]
    assert _kept_lines(caplog) == [f"Kept nothing of {label(URLS[1])} from the previous file: the feed could not be read in this run, and another feed gives again what the file held of it"]


DAMAGED = [  # a file of the run before that cannot be read whole, and how the line of the reading says it
    pytest.param(b'[{"title": "half of an entry"', "JSONDecodeError:", id="not-JSON"),  # the file of a write that failed, or of a restore cut short
    pytest.param(b'{"title": "yesterday"}\n', "ValueError: the file holds no list of articles", id="not-a-list"),  # JSON, and not the shape of the file
    pytest.param(b'[{"source": "tldr.tech/tech", "title": "Kept"}, "a line of text"]', "ValueError: the file holds no list of articles", id="a-record-of-another-kind"),
]


@pytest.mark.parametrize(("previous", "how"), DAMAGED)
def test_a_previous_file_that_cannot_be_read_whole_ends_the_run_with_error_and_leaves_every_file_as_it_is(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, previous: bytes, how: str) -> None:
    """T-496. The previous file is read to keep stories from it: one that is there and cannot be read whole ends the run with ``ETLError`` before anything
    is written. The helper says how in one line at ERROR, the wrapper of the script says the type and raises it, and the file stays as it is."""
    (root / LATEST).parent.mkdir(parents=True)
    (root / LATEST).write_bytes(previous)
    _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {URLS[0]: requests.exceptions.ConnectionError("the wire was cut")}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(ETLError):
        etl.main()

    said, closed = [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelno == logging.ERROR][-2:]
    assert said.startswith(f"The file of the run before could not be read whole ({how}") and said.endswith("): the run ends here and leaves the file as it is")
    assert closed == "Error in tldr.tech ETL process: ETLError"  # the type of the error alone
    assert _kept_lines(caplog) == []  # no edition says that nothing was kept: the reading ended first
    assert (root / LATEST).read_bytes() == previous
    assert [path.name for path in (root / LATEST).parent.iterdir()] == NAMES  # nothing written next to it either
