"""Google AI Blog (``news_get_google_ai_blog``): the feeds are asked for with ``requests`` and read by ``feedparser`` from bytes (T-374).

The module reads a primary feed and, when that one gives nothing, a fallback. Until the change ``feedparser.parse`` made the
request itself, and it raises for neither an HTTP error nor a connection never made: a dead feed came back as a feed without
entries, a run whose two addresses were dead ended with "the ETL read nothing" without a word of the cause, and nothing held
a timeout on the socket. Neither fetch had a retry loop; each has the one of the family now (three attempts, five seconds
apart), because a connection error and a timeout are worth another attempt. A failed request is logged with its cause (the
HTTP status, or the class of the exception: never the address). One address failing is still not a failed run: the other is
read, as before; the run ends with an error only when neither gives an entry, and then the previous file is kept. A 429 and
a 5xx are tried again too; any other 4xx, and an answer that carries a challenge, are not (T-362 / T-363).

No test touches the network: ``requests.get`` is faked, and the real one refuses every call a test forgets to fake. No test
reads or writes a real ``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
import socket
from pathlib import Path
from typing import Any

import feedparser
import pytest
import requests

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.news import news_get_google_ai_blog as etl
from src.utils import file_system

HOST = "ai.googleblog.com"
FALLBACK_HOST = "blog.google"
PUBLISHED = "Fri, 05 Dec 2026 09:00:00 GMT"
LINK = "https://blog.google/technology/ai/a-story/"
PREVIOUS = b'[{"title": "yesterday"}]'
LATEST = "google_ai_blog_latest.json"
BOTH = [etl.FEED_URL, etl.FALLBACK_FEED_URL]  # what the module asks for, in that order, when the first address gives nothing
CHALLENGE_HEADERS = {"cf-mitigated": "challenge", "Content-Type": "text/html"}
CHALLENGE_PAGE = b"<html><head><title>Just a moment...</title></head><body></body></html>"
# What the connection does when it fails: refused, cut while the answer is read, never answered. Each one raises its own class.
CONNECTION_FAILURES = [requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError]
# What no attempt can mend: the address is wrong, the answer cannot be decoded.
HOPELESS_REQUESTS = [requests.exceptions.TooManyRedirects, requests.exceptions.InvalidURL, requests.exceptions.ContentDecodingError]


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed: one ``<item>`` per argument, and a channel with nothing when there is none."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>Google AI Blog</title><link>https://blog.google/technology/ai/</link><description>posts</description>'
        + "".join(items)
        + "</channel></rss>"
    ).encode()


def _story(title: str = "A story", link: str = LINK, published: str = PUBLISHED) -> str:
    return f'<item><title>{title}</title><link>{link}</link><guid isPermaLink="false">tag:blogger.com,1999:blog-123.post-1</guid><pubDate>{published}</pubDate><category>ai</category><description>A summary</description></item>'


def _atom(*entries: str) -> bytes:
    """A well-formed Atom feed: one ``<entry>`` per argument."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom">\n  <title>Google AI Blog</title>\n  <link rel="alternate" href="https://blog.google/technology/ai/"/>\n  <id>tag:blogger.com,1999:blog-123</id>\n  <updated>2026-12-05T09:00:00Z</updated>\n'
        + "".join(entries)
        + "</feed>\n"
    ).encode()


def _post(title: str = "A story", link: str = LINK, updated: str = "2026-12-05T09:00:00Z") -> str:
    return f'  <entry><title>{title}</title><link rel="alternate" href="{link}"/><id>tag:blogger.com,1999:blog-123.post-1</id><updated>{updated}</updated><category term="ai"/><content type="html">&lt;p&gt;A summary&lt;/p&gt;</content></entry>\n'


# The document of the golden test: three posts in a known order, dated three ways (RFC 822 with an offset, RFC 822 with the
# offset of the other side, ISO 8601), summaries in HTML that the module strips. It declares no encoding, so the character set
# comes from the answer's Content-Type; its first link is relative, so it is completed from where the document came from.
DOCUMENT = (
    '<?xml version="1.0"?>\n<rss version="2.0">\n<channel>\n  <title>Google AI Blog</title>\n  <link>https://blog.google/technology/ai/</link>\n  <description>posts</description>\n'
    '  <item><title>Third: café &amp; code</title><link>/technology/ai/third/</link><guid isPermaLink="false">tag:blogger.com,1999:blog-123.post-3</guid><pubDate>Fri, 04 Dec 2026 17:30:00 +0000</pubDate><category>ai</category><category>research</category><description>&lt;p&gt;Body &lt;b&gt;three&lt;/b&gt;.&lt;/p&gt;</description></item>\n'
    '  <item><title>Second: una ni&#241;a</title><link>https://blog.google/technology/ai/second/</link><guid isPermaLink="false">tag:blogger.com,1999:blog-123.post-2</guid><pubDate>Thu, 03 Dec 2026 09:00:00 -0500</pubDate><category>products</category><description>&lt;p&gt;Body two&lt;/p&gt;</description></item>\n'
    '  <item><title>First</title><link>https://blog.google/technology/ai/first/</link><guid isPermaLink="false">tag:blogger.com,1999:blog-123.post-1</guid><pubDate>2026-12-02T23:15:00+01:00</pubDate><description>&lt;p&gt;Body one&lt;/p&gt;</description></item>\n'
    "</channel>\n</rss>\n"
).encode()

# The same three posts in the fallback's format, Atom: the link is an attribute there, and the date is the updated one.
ATOM_SECOND = '  <entry><title>Second: una ni&#241;a</title><link rel="alternate" href="https://blog.google/technology/ai/second/"/><id>tag:blogger.com,1999:blog-123.post-2</id><updated>2026-12-03T09:00:00-05:00</updated><category term="products"/><content type="html">&lt;p&gt;Body two&lt;/p&gt;</content></entry>\n'
ATOM = (
    '<?xml version="1.0"?>\n<feed xmlns="http://www.w3.org/2005/Atom">\n  <title>Google AI Blog</title>\n  <link rel="alternate" href="https://blog.google/technology/ai/"/>\n  <id>tag:blogger.com,1999:blog-123</id>\n  <updated>2026-12-05T09:00:00Z</updated>\n'
    '  <entry><title>Third: café &amp; code</title><link rel="alternate" href="/technology/ai/third/"/><id>tag:blogger.com,1999:blog-123.post-3</id><published>2026-12-04T17:30:00Z</published><updated>2026-12-04T18:30:00+01:00</updated><author><name>Ada Lovelace</name></author><category term="ai"/><category term="research"/><content type="html">&lt;p&gt;Body &lt;b&gt;three&lt;/b&gt;.&lt;/p&gt;</content></entry>\n'
    + ATOM_SECOND
    + '  <entry><title>First</title><link rel="alternate" href="/technology/ai/first/"/><id>tag:blogger.com,1999:blog-123.post-1</id><published>2026-12-02T23:15:00+01:00</published><updated>2026-12-02T23:15:00+01:00</updated><content type="html">&lt;p&gt;Body one&lt;/p&gt;</content></entry>\n'
    "</feed>\n"
).encode()


class _Answer:
    """What ``requests.get`` hands back: a status, the document in bytes and the headers of the answer."""

    def __init__(self, content: bytes = b"", status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self.content = content
        self.headers = dict(headers) if headers is not None else {"Content-Type": "application/rss+xml; charset=utf-8"}
        self.url = ""  # the address asked, as requests fills it


DOCUMENTS = {etl.FEED_URL: _Answer(DOCUMENT), etl.FALLBACK_FEED_URL: _Answer(ATOM)}  # for ``capture.py``: what each address answers
DEFAULT = _Answer(_rss(_story()))  # for ``capture.py``: what any other address answers
DEAD: set[str] = set()  # for ``capture.py``: the addresses its fake server refuses


def _post_records() -> list[list[Any]]:
    """The posts the fetch builds: title, link, date, summary, categories, author and guid, in the order of the feed."""
    return [[post["title"], post["link"], post["published"], post["summary"], post["categories"], post["author"], post["guid"]] for post in etl.fetch_google_ai_blog()]


def records() -> list[list[Any]]:
    """What the primary feed gives."""
    return _post_records()


def records_fallback() -> list[list[Any]]:
    """What the fallback feed gives while the primary one is dead (``capture.py`` refuses the addresses in ``DEAD``)."""
    return _post_records()


GOLDEN = [
    ["Third: café & code", "https://ai.googleblog.com/technology/ai/third/", "2026-12-04T17:30:00+00:00", "Body three.", ["ai", "research"], "", "tag:blogger.com,1999:blog-123.post-3"],
    ["Second: una niña", "https://blog.google/technology/ai/second/", "2026-12-03T09:00:00-05:00", "Body two", ["products"], "", "tag:blogger.com,1999:blog-123.post-2"],
    ["First", "https://blog.google/technology/ai/first/", "2026-12-02T23:15:00+01:00", "Body one", [], "", "tag:blogger.com,1999:blog-123.post-1"],
]  # captured on the unchanged module, through feedparser's own fetch, before T-374: the primary feed

GOLDEN_FALLBACK = [
    ["Third: café & code", "https://blog.google/technology/ai/third/", "2026-12-04T17:30:00+00:00", "Body three.", ["ai", "research"], "Ada Lovelace", "tag:blogger.com,1999:blog-123.post-3"],
    ["Second: una niña", "https://blog.google/technology/ai/second/", "2026-12-03T09:00:00-05:00", "Body two", ["products"], "", "tag:blogger.com,1999:blog-123.post-2"],
    ["First", "https://blog.google/technology/ai/first/", "2026-12-02T23:15:00+01:00", "Body one", [], "", "tag:blogger.com,1999:blog-123.post-1"],
]  # captured the same way: the fallback feed while the primary one is dead. The third post carries a date of publication and a
# date of change that are the same instant written two ways: until T-397 (8) the module kept the second, and now it keeps the first.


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
        raise AssertionError("the Google AI Blog tests never touch the network")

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
    """The file of the last good run. A failed run must leave it as it is, and write no dated copy next to it."""
    folder = root / "data" / "news"
    folder.mkdir(parents=True)
    (folder / LATEST).write_bytes(PREVIOUS)
    return folder


def _assert_kept(folder: Path) -> None:
    assert [path.name for path in folder.iterdir()] == [LATEST]
    assert (folder / LATEST).read_bytes() == PREVIOUS


def _dead(status: int) -> _Answer:
    """An answer that refuses the feed with ``status``."""
    return _Answer(b"<html><body>no</body></html>", status, {"Content-Type": "text/html"})


def _saved(root: Path) -> list[dict[str, Any]]:
    return json.loads((root / "data" / "news" / LATEST).read_text(encoding="utf-8"))


def test_a_good_feed_gives_the_records_of_before(monkeypatch: pytest.MonkeyPatch) -> None:
    """Same titles, links, dates, summaries, categories, authors, ids and order as the module produced while feedparser fetched the feed itself (T-374)."""
    calls = _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    assert records() == GOLDEN
    assert [call["url"] for call in calls] == [etl.FEED_URL]  # the fallback is not asked once the primary feed has entries


def test_the_fallback_feed_gives_the_records_of_before_when_the_primary_one_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fallback is an Atom feed: its link is an attribute and its date is the updated one, read from bytes as feedparser read it while it fetched the feed itself."""
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {etl.FEED_URL: _dead(403)}))

    assert records() == GOLDEN_FALLBACK
    assert [call["url"] for call in calls] == BOTH  # a refusal is not tried again; the fallback is read


def test_a_feed_with_three_entries_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    etl.main()

    folder = root / "data" / "news"
    saved = _saved(root)
    assert [[post["title"], post["link"], post["published"]] for post in saved] == [record[:3] for record in GOLDEN]
    assert all(post["source"] == "google_ai_blog" and post["source_category"] == "ai_research" and post["platform"] == "google_ai_blog" for post in saved)
    assert all(
        set(post) == {"source", "source_category", "title", "link", "published", "summary", "author", "categories", "guid", "fetched_at", "platform", "content_type", "language", "region"} for post in saved
    )
    (dated,) = [path for path in folder.iterdir() if path.name.startswith("google_ai_blog_2") and path.suffix == ".json"]
    assert json.loads(dated.read_text(encoding="utf-8")) == saved  # the dated copy of the run
    latest_csv = (folder / "google_ai_blog_latest.csv").read_bytes()
    assert latest_csv != PREVIOUS and latest_csv.startswith(b"source,source_category,title,link,published,summary,author,categories,guid,fetched_at,platform,content_type,language,region")
    assert len(list(folder.iterdir())) == 4 and sleeps == []  # two JSON files, two CSV files; a healthy run never waits


def test_the_request_carries_the_user_agent_of_the_scrapers(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The user agent of the scrapers (T-336; T-396), the other headers as feedparser made them, and a timeout on the socket: there was none."""
    calls = _serve(monkeypatch, _Answer(_rss(_story())))

    etl.main()

    (call,) = calls
    assert call["url"] == etl.FEED_URL
    assert call["headers"] == {"User-Agent": SCRAPER_DEFAULT_USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}
    assert call["timeout"] == 30


@pytest.mark.parametrize("error", CONNECTION_FAILURES)
def test_a_connection_failure_on_both_addresses_is_tried_three_times_each_and_ends_the_run(
    monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], error: type[Exception]
) -> None:
    """Refused, cut or never answered on both addresses: three attempts each, the class of the failure in the log, and the run fails."""
    folder = _previous(root)
    calls = _serve(monkeypatch, error(f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: /rss"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == [etl.FEED_URL] * 3 + [etl.FALLBACK_FEED_URL] * 3  # three attempts on each address
    assert sleeps == [5, 5, 5, 5]  # the pause before the second and the third attempt of each address
    assert (
        f"Error fetching {HOST} after 3 attempts: {error.__name__}" in caplog.text and f"Error fetching {FALLBACK_HOST} after 3 attempts: {error.__name__}" in caplog.text
    )  # the cause: the class, never the message, which quotes the address
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_connection_failure_once_on_the_primary_feed_is_tried_again_and_the_feed_is_read(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The first attempt fails and the second gives the feed: one pause, the cause in the log, and the run saves the posts."""
    calls = _serve(monkeypatch, DEFAULT, **{etl.FEED_URL: [requests.exceptions.ConnectionError("the wire was cut"), _Answer(_rss(_story()))]})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == [etl.FEED_URL] * 2 and sleeps == [5]
    assert "ConnectionError" in caplog.text and "Error" not in [record.levelname for record in caplog.records]
    (post, *_) = _saved(root)
    assert post["title"] == "A story"


def test_a_primary_feed_that_stays_unreachable_leads_to_the_fallback_feed(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The primary feed fails three times: the cause is in the log, the fallback is read, and the run saves its posts."""
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {etl.FEED_URL: requests.exceptions.ConnectTimeout("never answered")}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == [etl.FEED_URL] * 3 + [etl.FALLBACK_FEED_URL] and sleeps == [5, 5]
    assert f"Error fetching {HOST} after 3 attempts: ConnectTimeout" in caplog.text
    _assert_no_address(caplog.records)
    assert [[post["title"], post["link"], post["published"]] for post in _saved(root)] == [record[:3] for record in GOLDEN_FALLBACK]


@pytest.mark.parametrize("status", [403, 404])
def test_a_refusal_on_both_addresses_ends_the_run_with_the_cause_in_the_log(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    """HTTP 403 or 404: each address once, both causes in the log, the run ends with an error and the previous file is kept."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _dead(status))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == BOTH  # each address once: any other 4xx is not tried again
    assert sleeps == []
    assert f"Error fetching {HOST} after 1 attempt: HTTP {status}" in caplog.text and f"Error fetching {FALLBACK_HOST} after 1 attempt: HTTP {status}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


@pytest.mark.parametrize("status", [500, 429])
def test_a_server_error_or_a_rate_limit_on_both_addresses_is_tried_three_times_each_and_ends_the_run(
    monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int
) -> None:
    folder = _previous(root)
    calls = _serve(monkeypatch, _dead(status))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == [etl.FEED_URL] * 3 + [etl.FALLBACK_FEED_URL] * 3  # a 5xx and a 429 are tried again
    assert sleeps == [5, 5, 5, 5]
    assert f"Error fetching {HOST} after 3 attempts: HTTP {status}" in caplog.text and f"Error fetching {FALLBACK_HOST} after 3 attempts: HTTP {status}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


@pytest.mark.parametrize("status", [429, 503])
def test_a_rate_limit_or_an_error_behind_a_challenge_is_not_tried_again(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    """The status alone would be tried again; Cloudflare's header says a plain client will never pass."""
    _previous(root)  # the previous files must survive this too
    calls = _serve(monkeypatch, _Answer(b"", status, CHALLENGE_HEADERS))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == BOTH and sleeps == []
    assert f"Error fetching {HOST} after 1 attempt: HTTP {status}, Cloudflare challenge" in caplog.text and f"Error fetching {FALLBACK_HOST} after 1 attempt: HTTP {status}, Cloudflare challenge" in caplog.text


def test_a_challenge_page_with_status_200_ends_the_run_and_names_the_cause(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """Until the change such a page was a feed without entries: "the ETL read nothing" said nothing of the challenge."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(CHALLENGE_PAGE, 200, {"Content-Type": "text/html"}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == BOTH and sleeps == []
    assert f"Error fetching {HOST} after 1 attempt: HTTP 200, Cloudflare challenge" in caplog.text and f"Error fetching {FALLBACK_HOST} after 1 attempt: HTTP 200, Cloudflare challenge" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_challenge_page_on_the_primary_feed_leads_to_the_fallback_feed(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """A challenge is never tried again, and one address behind a challenge is no reason to give the run up while the other can be read."""
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {etl.FEED_URL: _Answer(CHALLENGE_PAGE, 200, {"Content-Type": "text/html"})}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == BOTH and sleeps == []
    assert f"Error fetching {HOST} after 1 attempt: HTTP 200, Cloudflare challenge" in caplog.text
    _assert_no_address(caplog.records)
    assert [post["title"] for post in _saved(root)] == [record[0] for record in GOLDEN_FALLBACK]


@pytest.mark.parametrize("error", HOPELESS_REQUESTS)
def test_a_request_no_attempt_can_mend_is_asked_once_on_each_address_and_ends_the_run(
    monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], error: type[Exception]
) -> None:
    folder = _previous(root)
    calls = _serve(monkeypatch, error("the address leads in circles"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == BOTH and sleeps == []
    assert f"Error fetching {HOST} after 1 attempt: {error.__name__}" in caplog.text and f"Error fetching {FALLBACK_HOST} after 1 attempt: {error.__name__}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_primary_feed_without_entries_is_asked_once_and_the_fallback_is_read(monkeypatch: pytest.MonkeyPatch, sleeps: list[float]) -> None:
    """An empty feed is an answer, not a failure: there is nothing to try again, and the fallback is read as before."""
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {etl.FEED_URL: _Answer(_rss())}))

    assert records() == GOLDEN_FALLBACK
    assert [call["url"] for call in calls] == BOTH and sleeps == []


def test_a_feed_without_entries_on_either_address_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """Both feeds answered, with nothing in them: a run that reads nothing is no success."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(_rss()), **{etl.FALLBACK_FEED_URL: _Answer(_atom())})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == BOTH and sleeps == []
    _assert_kept(folder)


def test_a_feed_whose_first_entry_is_titled_just_a_moment_is_read(monkeypatch: pytest.MonkeyPatch, sleeps: list[float]) -> None:
    """No title says a challenge (T-392): an answer that is a feed, by its status and its content type, is read. Until now the first
    4,000 bytes of the document were searched for "<title>Just a moment", and a feed whose channel or first entry began so was
    refused as Cloudflare's interstitial: both addresses were, and the run read nothing."""
    calls = _serve(monkeypatch, _Answer(_rss(_story("Just a moment of quiet among the headlines"), _story("A story", f"{LINK}/again"))))

    assert [record[:2] for record in records()] == [["Just a moment of quiet among the headlines", LINK], ["A story", f"{LINK}/again"]]
    assert [call["url"] for call in calls] == [etl.FEED_URL]  # the primary feed gave entries: the fallback is not asked


CORRECTED_LATER = (
    '  <entry><title>Corrected a day later</title><link rel="alternate" href="https://blog.google/technology/ai/corrected/"/><id>tag:blogger.com,1999:blog-123.post-9</id>'
    '<published>2026-12-04T17:30:00Z</published><updated>2026-12-05T09:00:00Z</updated><content type="html">&lt;p&gt;Body&lt;/p&gt;</content></entry>\n'
)


def test_the_date_of_publication_is_kept_over_the_date_of_the_last_change(monkeypatch: pytest.MonkeyPatch) -> None:
    """T-397 (8): until now the module preferred ``updated``, the date of the last change. A post corrected a day after it went out
    was dated by the correction, and sorted and showed as published that day."""
    _serve(monkeypatch, DEFAULT, **{etl.FEED_URL: _dead(404), etl.FALLBACK_FEED_URL: _Answer(_atom(CORRECTED_LATER))})

    (post,) = etl.fetch_google_ai_blog()

    assert post["published"] == "2026-12-04T17:30:00+00:00"  # the day it went out, not the day it was corrected


def test_an_entry_with_no_date_of_publication_keeps_the_date_of_its_last_change(monkeypatch: pytest.MonkeyPatch) -> None:
    """The second post of the fallback's fixture carries ``updated`` alone: it is its date, as before."""
    _serve(monkeypatch, DEFAULT, **{etl.FEED_URL: _dead(404), etl.FALLBACK_FEED_URL: _Answer(_atom(ATOM_SECOND))})

    (post,) = etl.fetch_google_ai_blog()

    assert post["published"] == "2026-12-03T09:00:00-05:00"
