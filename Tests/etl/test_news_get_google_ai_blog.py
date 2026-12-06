"""Google AI Blog (``news_get_google_ai_blog``): the feeds are asked for with ``requests`` and read by ``feedparser`` from bytes (T-374).

The module reads one feed, at the address of the blog. Until T-389 it asked first the feed that Blogger served and then, when that
one gave nothing, the one of the blog: the first answered 404 at every cycle, so the second was read every time, after a request
that could not succeed. Until T-374 ``feedparser.parse`` made the request itself, and it raises for neither an HTTP error nor a
connection never made: a dead feed came back as a feed without entries, a run whose address was dead ended with "the ETL read
nothing" without a word of the cause, and nothing held a timeout on the socket. The fetch had no retry loop; it has the one of the
family now (three attempts, five seconds apart), because a connection error and a timeout are worth another attempt. A failed
request is logged with its cause (the HTTP status, or the class of the exception: never the address). The run ends with an error
when the feed gives no entry, and then the previous file is kept. A 429 and a 5xx are tried again too; any other 4xx, and an answer
that carries a challenge, are not (T-362 / T-363).

No test touches the network: ``requests.get`` is faked, and the real one refuses every call a test forgets to fake. No test
reads or writes a real ``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
import socket
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import feedparser
import pytest
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news import news_get_google_ai_blog as etl
from src.services.content_search import ContentSearchIndex
from src.utils import datetime_utils, file_system
from Tests.etl.clocks import madrid_clock, utc_clock

FEED = "https://blog.google/technology/ai/rss/"  # the address the module asks (T-389): written here as a literal, so that a test pins it
DEAD_ADDRESS = "https://ai.googleblog.com/feeds/posts/default?alt=rss"  # the feed Blogger served: it answers 404, and the module asks it no more
HOST = "blog.google"
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address
PUBLISHED = "Fri, 05 Dec 2026 09:00:00 GMT"
LINK = "https://blog.google/technology/ai/a-story/"
PREVIOUS = b'[{"title": "yesterday"}]'
LATEST = "google_ai_blog_latest.json"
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


# A document with three posts in a known order, dated three ways (RFC 822 with an offset, RFC 822 with the offset of the other side,
# ISO 8601), summaries in HTML that the module strips. It declares no encoding, so the character set comes from the answer's
# Content-Type; its first link is relative, so it is completed from where the document came from.
DOCUMENT = (
    '<?xml version="1.0"?>\n<rss version="2.0">\n<channel>\n  <title>Google AI Blog</title>\n  <link>https://blog.google/technology/ai/</link>\n  <description>posts</description>\n'
    '  <item><title>Third: café &amp; code</title><link>/technology/ai/third/</link><guid isPermaLink="false">tag:blogger.com,1999:blog-123.post-3</guid><pubDate>Fri, 04 Dec 2026 17:30:00 +0000</pubDate><category>ai</category><category>research</category><description>&lt;p&gt;Body &lt;b&gt;three&lt;/b&gt;.&lt;/p&gt;</description></item>\n'
    '  <item><title>Second: una ni&#241;a</title><link>https://blog.google/technology/ai/second/</link><guid isPermaLink="false">tag:blogger.com,1999:blog-123.post-2</guid><pubDate>Thu, 03 Dec 2026 09:00:00 -0500</pubDate><category>products</category><description>&lt;p&gt;Body two&lt;/p&gt;</description></item>\n'
    '  <item><title>First</title><link>https://blog.google/technology/ai/first/</link><guid isPermaLink="false">tag:blogger.com,1999:blog-123.post-1</guid><pubDate>2026-12-02T23:15:00+01:00</pubDate><description>&lt;p&gt;Body one&lt;/p&gt;</description></item>\n'
    "</channel>\n</rss>\n"
).encode()

# The same three posts in the other format a feed has, Atom: the link is an attribute there, and an entry may carry a date of change besides its
# date of publication.
ATOM_SECOND = '  <entry><title>Second: una ni&#241;a</title><link rel="alternate" href="https://blog.google/technology/ai/second/"/><id>tag:blogger.com,1999:blog-123.post-2</id><updated>2026-12-03T09:00:00-05:00</updated><category term="products"/><content type="html">&lt;p&gt;Body two&lt;/p&gt;</content></entry>\n'
ATOM = (
    '<?xml version="1.0"?>\n<feed xmlns="http://www.w3.org/2005/Atom">\n  <title>Google AI Blog</title>\n  <link rel="alternate" href="https://blog.google/technology/ai/"/>\n  <id>tag:blogger.com,1999:blog-123</id>\n  <updated>2026-12-05T09:00:00Z</updated>\n'
    '  <entry><title>Third: café &amp; code</title><link rel="alternate" href="/technology/ai/third/"/><id>tag:blogger.com,1999:blog-123.post-3</id><published>2026-12-04T17:30:00Z</published><updated>2026-12-04T18:30:00+01:00</updated><author><name>Ada Lovelace</name></author><category term="ai"/><category term="research"/><content type="html">&lt;p&gt;Body &lt;b&gt;three&lt;/b&gt;.&lt;/p&gt;</content></entry>\n'
    + ATOM_SECOND
    + '  <entry><title>First</title><link rel="alternate" href="/technology/ai/first/"/><id>tag:blogger.com,1999:blog-123.post-1</id><published>2026-12-02T23:15:00+01:00</published><updated>2026-12-02T23:15:00+01:00</updated><content type="html">&lt;p&gt;Body one&lt;/p&gt;</content></entry>\n'
    "</feed>\n"
).encode()

# The feed of the blog in the shape its parser reads, written by hand (T-389) and not fetched: no test reaches the network. RSS 2.0, with what
# the module reads of an item: its title, link, guid, pubDate, description, dc:creator and category. Three posts, dated as RSS writes a date.
BLOG_FEED = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:content="http://purl.org/rss/1.0/modules/content/">\n'
    '<channel>\n  <title>Google AI Blog</title>\n  <link>https://blog.google/technology/ai/</link>\n  <description>The latest news from Google AI.</description>\n'
    '  <item>\n    <title>Third: a model for the weekend</title>\n'
    '    <link>https://blog.google/technology/ai/a-model-for-the-weekend/</link>\n'
    '    <dc:creator><![CDATA[Ada Lovelace]]></dc:creator>\n'
    '    <pubDate>Fri, 04 Dec 2026 17:30:00 +0000</pubDate>\n'
    '    <category><![CDATA[AI]]></category>\n    <category><![CDATA[Research]]></category>\n'
    '    <guid isPermaLink="false">https://blog.google/technology/ai/a-model-for-the-weekend/</guid>\n'
    '    <description><![CDATA[<p>Body <b>three</b>.</p>]]></description>\n'
    '    <content:encoded><![CDATA[<p>Body <b>three</b>, and more of it.</p>]]></content:encoded>\n  </item>\n'
    '  <item>\n    <title>Second: una niña builds a robot</title>\n'
    '    <link>https://blog.google/technology/ai/una-nina-builds-a-robot/</link>\n'
    '    <pubDate>Thu, 03 Dec 2026 09:00:00 GMT</pubDate>\n'
    '    <category><![CDATA[Products]]></category>\n'
    '    <guid isPermaLink="false">https://blog.google/technology/ai/una-nina-builds-a-robot/</guid>\n'
    '    <description><![CDATA[<p>Body two &amp; a half</p>]]></description>\n  </item>\n'
    '  <item>\n    <title>First</title>\n'
    '    <link>https://blog.google/technology/ai/first/</link>\n'
    '    <pubDate>2026-12-02T23:15:00+01:00</pubDate>\n'
    '    <guid isPermaLink="false">https://blog.google/technology/ai/first/</guid>\n'
    '    <description><![CDATA[<p>Body one</p>]]></description>\n  </item>\n'
    "</channel>\n</rss>\n"
).encode()


class _Answer:
    """What ``requests.get`` hands back: a status, the document in bytes and the headers of the answer."""

    def __init__(self, content: bytes = b"", status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self.content = content
        self.headers = dict(headers) if headers is not None else {"Content-Type": "application/rss+xml; charset=utf-8"}
        self.url = ""  # the address asked, as requests fills it


DOCUMENTS = {etl.FEED_URL: _Answer(DOCUMENT)}  # for ``capture.py``: what the address answers
DEFAULT = _Answer(_rss(_story()))  # for ``capture.py``: what any other address answers
DEAD: set[str] = set()  # for ``capture.py``: the addresses its fake server refuses


def _post_records() -> list[list[Any]]:
    """The posts the fetch builds: title, link, date, summary, categories, author and guid, in the order of the feed."""
    return [[post["title"], post["link"], post["published"], post["summary"], post["categories"], post["author"], post["guid"]] for post in etl.fetch_google_ai_blog()]


def records() -> list[list[Any]]:
    """What the feed gives."""
    return _post_records()


GOLDEN = [
    ["Third: café & code", "https://blog.google/technology/ai/third/", "2026-12-04T17:30:00+00:00", "Body three.", ["ai", "research"], "", "tag:blogger.com,1999:blog-123.post-3"],
    ["Second: una niña", "https://blog.google/technology/ai/second/", "2026-12-03T09:00:00-05:00", "Body two", ["products"], "", "tag:blogger.com,1999:blog-123.post-2"],
    ["First", "https://blog.google/technology/ai/first/", "2026-12-02T23:15:00+01:00", "Body one", [], "", "tag:blogger.com,1999:blog-123.post-1"],
]  # captured on the unchanged module, through feedparser's own fetch, before T-374. The first link of the document is relative, and is completed from
# the address it came from: Blogger's in the capture, the blog's since T-389 (read at that address on the unchanged module of T-389).

GOLDEN_ATOM = [
    ["Third: café & code", "https://blog.google/technology/ai/third/", "2026-12-04T17:30:00+00:00", "Body three.", ["ai", "research"], "Ada Lovelace", "tag:blogger.com,1999:blog-123.post-3"],
    ["Second: una niña", "https://blog.google/technology/ai/second/", "2026-12-03T09:00:00-05:00", "Body two", ["products"], "", "tag:blogger.com,1999:blog-123.post-2"],
    ["First", "https://blog.google/technology/ai/first/", "2026-12-02T23:15:00+01:00", "Body one", [], "", "tag:blogger.com,1999:blog-123.post-1"],
]  # captured the same way, while the module read this document as its fallback. The third post carries a date of publication and a date of change that
# are the same instant written two ways: until T-397 (8) the module kept the second, and now it keeps the first.

GOLDEN_BLOG = [
    ["Third: a model for the weekend", "https://blog.google/technology/ai/a-model-for-the-weekend/", "2026-12-04T17:30:00+00:00", "Body three.", ["AI", "Research"], "Ada Lovelace", "https://blog.google/technology/ai/a-model-for-the-weekend/"],
    ["Second: una niña builds a robot", "https://blog.google/technology/ai/una-nina-builds-a-robot/", "2026-12-03T09:00:00+00:00", "Body two &amp; a half", ["Products"], "", "https://blog.google/technology/ai/una-nina-builds-a-robot/"],
    ["First", "https://blog.google/technology/ai/first/", "2026-12-02T23:15:00+01:00", "Body one", [], "", "https://blog.google/technology/ai/first/"],
]  # captured on the unchanged module of T-389, while it read this document as its fallback; the date of the second post is the one it gives since T-390 (2).
# The second post is dated ``GMT``: until T-390 (2) the module read such a date through ``%Z``, which drops the zone, and the record said
# ``2026-12-03T09:00:00``. It keeps its ``+00:00`` now, as every reader already took it. The summary of that post keeps the ``&amp;`` the document wrote inside CDATA.


def _serve(monkeypatch: pytest.MonkeyPatch, default: _Answer | Exception, **answers: Any) -> list[dict[str, Any]]:
    """Make ``requests.get`` answer every address with ``default``, except the addresses in ``answers`` and the dead address.

    An answer is a status with its document (``_Answer``) or an exception to raise; a list of them is used one per call, the
    last one repeating. The dead address of Blogger answers 404, as the real one does (T-389, T-402), and the call is recorded
    like any other. Returns the calls, in order: an address the retry loop tries again appears once per attempt.
    """
    calls: list[dict[str, Any]] = []

    def get(url: str, **kwargs: Any) -> _Answer:
        calls.append({"url": url, **kwargs})
        answer = _dead(404) if url == DEAD_ADDRESS else answers.get(url, default)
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


def test_the_module_asks_one_address_and_it_is_the_feed_of_the_blog(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """T-389: until now two, the dead one first. The address is pinned here by its text, and a healthy run asks it once and no other."""
    assert etl.FEED_URL == FEED and not hasattr(etl, "FALLBACK_FEED_URL")
    calls = _serve(monkeypatch, _Answer(BLOG_FEED))

    etl.main()

    assert [call["url"] for call in calls] == [FEED]
    (post, *_) = _saved(root)
    assert post["title"] == "Third: a model for the weekend" and sleeps == []


def test_the_feed_of_the_blog_gives_the_records_of_before(monkeypatch: pytest.MonkeyPatch) -> None:
    """Same titles, links, dates, summaries, categories, authors, ids and order for the feed of the blog as before its address was the only one
    asked (T-389). The records were captured on the unchanged module, while it read this document as its fallback."""
    calls = _serve(monkeypatch, _Answer(BLOG_FEED))

    assert records() == GOLDEN_BLOG
    assert [call["url"] for call in calls] == [FEED]


NEVER_ANSWERS = {
    "a healthy feed": _Answer(BLOG_FEED),
    "a refusal": _dead(404),
    "a server error": _dead(503),
    "a challenge page": _Answer(CHALLENGE_PAGE, 200, {"Content-Type": "text/html"}),
    "a feed without entries": _Answer(_rss()),
    "a connection that fails": requests.exceptions.ConnectionError("the wire was cut"),
}


@pytest.mark.parametrize("answer", list(NEVER_ANSWERS.values()), ids=list(NEVER_ANSWERS))
def test_the_dead_address_of_blogger_is_never_asked_whatever_the_feed_answers(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float], answer: Any) -> None:
    """Until now the module asked it first at every cycle, and it answered 404 (T-389, T-402). The fake server answers 404 there, as the real one
    does, and records the call: a run that reads the feed, and one that fails, ask the address of the blog alone."""
    _previous(root)
    calls = _serve(monkeypatch, answer)

    if answer is NEVER_ANSWERS["a healthy feed"]:
        etl.main()
    else:
        with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
            etl.main()

    assert calls and all(call["url"] == FEED for call in calls)


def test_a_good_feed_gives_the_records_of_before(monkeypatch: pytest.MonkeyPatch) -> None:
    """Same titles, links, dates, summaries, categories, authors, ids and order as the module produced while feedparser fetched the feed itself (T-374)."""
    calls = _serve(monkeypatch, _Answer(DOCUMENT))

    assert records() == GOLDEN
    assert [call["url"] for call in calls] == [etl.FEED_URL]


def test_an_atom_document_at_the_address_gives_the_records_of_before(monkeypatch: pytest.MonkeyPatch) -> None:
    """The address may answer an Atom document: its link is an attribute, and it is read from bytes as feedparser read it while it fetched the feed itself."""
    calls = _serve(monkeypatch, _Answer(ATOM))

    assert records() == GOLDEN_ATOM
    assert [call["url"] for call in calls] == [etl.FEED_URL]


def test_a_feed_with_three_entries_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    _serve(monkeypatch, _Answer(DOCUMENT))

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


def test_the_request_carries_the_user_agent_of_watchtower(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The name Watchtower asks under (T-336; T-396), the other headers as feedparser made them, and a timeout on the socket: there was none."""
    calls = _serve(monkeypatch, _Answer(_rss(_story())))

    etl.main()

    (call,) = calls
    assert call["url"] == etl.FEED_URL
    assert call["headers"] == {"User-Agent": WATCHTOWER_USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}
    assert call["timeout"] == 30


@pytest.mark.parametrize("error", CONNECTION_FAILURES)
def test_a_connection_failure_is_tried_three_times_and_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], error: type[Exception]) -> None:
    """Refused, cut or never answered: three attempts, the class of the failure in the log, and the run fails with the previous file kept."""
    folder = _previous(root)
    calls = _serve(monkeypatch, error(f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: /rss"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == [etl.FEED_URL] * 3  # one attempt and two retries
    assert sleeps == [5, 5]  # the pause before the second and the third attempt
    assert f"Error fetching {HOST} after 3 attempts: {error.__name__}" in caplog.text  # the cause: the class, never the message, which quotes the address
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_connection_failure_once_is_tried_again_and_the_feed_is_read(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """The first attempt fails and the second gives the feed: one pause, the cause in the log, and the run saves the posts."""
    calls = _serve(monkeypatch, _Answer(_rss(_story())), **{etl.FEED_URL: [requests.exceptions.ConnectionError("the wire was cut"), _Answer(_rss(_story()))]})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == [etl.FEED_URL] * 2 and sleeps == [5]
    assert "ConnectionError" in caplog.text and "Error" not in [record.levelname for record in caplog.records]
    (post, *_) = _saved(root)
    assert post["title"] == "A story"


def test_the_line_of_a_feed_that_could_not_be_read_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The line interpolated the exception itself. It names its type alone: the message of an exception may quote an address (T-397)."""
    _previous(root)

    def unreachable(*_: Any) -> feedparser.FeedParserDict:
        raise etl.GoogleAIBlogFeedUnavailable(MARK)

    monkeypatch.setattr(etl, "_fetch_feed", unreachable)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    errors = [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelname == "ERROR"]
    assert errors == ["Failed to fetch Google AI Blog feed: GoogleAIBlogFeedUnavailable", etl.NOTHING_READ_MESSAGE]
    assert not any(MARK in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("status", [403, 404])
def test_a_refusal_ends_the_run_with_the_cause_in_the_log(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    """HTTP 403 or 404: the address once, the cause in the log, the run ends with an error and the previous file is kept."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _dead(status))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == [etl.FEED_URL]  # once: any other 4xx is not tried again
    assert sleeps == []
    assert f"Error fetching {HOST} after 1 attempt: HTTP {status}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


@pytest.mark.parametrize("status", [500, 429])
def test_a_server_error_or_a_rate_limit_is_tried_three_times_and_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    folder = _previous(root)
    calls = _serve(monkeypatch, _dead(status))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == [etl.FEED_URL] * 3  # a 5xx and a 429 are tried again
    assert sleeps == [5, 5]
    assert f"Error fetching {HOST} after 3 attempts: HTTP {status}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


@pytest.mark.parametrize("status", [429, 503])
def test_a_rate_limit_or_an_error_behind_a_challenge_is_not_tried_again(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], status: int) -> None:
    """The status alone would be tried again; Cloudflare's header says a plain client will never pass."""
    _previous(root)  # the previous file must survive this too
    calls = _serve(monkeypatch, _Answer(b"", status, CHALLENGE_HEADERS))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == [etl.FEED_URL] and sleeps == []
    assert f"Error fetching {HOST} after 1 attempt: HTTP {status}, Cloudflare challenge" in caplog.text


def test_a_challenge_page_with_status_200_ends_the_run_and_names_the_cause(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """Until T-362 such a page was a feed without entries: "the ETL read nothing" said nothing of the challenge."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(CHALLENGE_PAGE, 200, {"Content-Type": "text/html"}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == [etl.FEED_URL] and sleeps == []
    assert f"Error fetching {HOST} after 1 attempt: HTTP 200, Cloudflare challenge" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


@pytest.mark.parametrize("error", HOPELESS_REQUESTS)
def test_a_request_no_attempt_can_mend_is_asked_once_and_ends_the_run(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], error: type[Exception]) -> None:
    folder = _previous(root)
    calls = _serve(monkeypatch, error("the address leads in circles"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == [etl.FEED_URL] and sleeps == []
    assert f"Error fetching {HOST} after 1 attempt: {error.__name__}" in caplog.text
    _assert_no_address(caplog.records)
    _assert_kept(folder)


def test_a_feed_without_entries_is_asked_once_and_fails_the_run_keeping_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """An empty feed is an answer, not a failure: there is nothing to try again. It gives no entry, and a run that reads nothing is no success."""
    folder = _previous(root)
    calls = _serve(monkeypatch, _Answer(_rss()))

    with pytest.raises(RuntimeError, match="Google AI Blog ETL read nothing"):
        etl.main()

    assert [call["url"] for call in calls] == [etl.FEED_URL] and sleeps == []
    _assert_kept(folder)


def test_a_feed_whose_first_entry_is_titled_just_a_moment_is_read(monkeypatch: pytest.MonkeyPatch, sleeps: list[float]) -> None:
    """No title says a challenge (T-392): an answer that is a feed, by its status and its content type, is read. Until T-392 the first
    4,000 bytes of the document were searched for "<title>Just a moment", and a feed whose channel or first entry began so was
    refused as Cloudflare's interstitial: the module read nothing."""
    calls = _serve(monkeypatch, _Answer(_rss(_story("Just a moment of quiet among the headlines"), _story("A story", f"{LINK}/again"))))

    assert [record[:2] for record in records()] == [["Just a moment of quiet among the headlines", LINK], ["A story", f"{LINK}/again"]]
    assert [call["url"] for call in calls] == [etl.FEED_URL]


CORRECTED_LATER = (
    '  <entry><title>Corrected a day later</title><link rel="alternate" href="https://blog.google/technology/ai/corrected/"/><id>tag:blogger.com,1999:blog-123.post-9</id>'
    '<published>2026-12-04T17:30:00Z</published><updated>2026-12-05T09:00:00Z</updated><content type="html">&lt;p&gt;Body&lt;/p&gt;</content></entry>\n'
)


def test_the_date_of_publication_is_kept_over_the_date_of_the_last_change(monkeypatch: pytest.MonkeyPatch) -> None:
    """T-397 (8): until now the module preferred ``updated``, the date of the last change. A post corrected a day after it went out
    was dated by the correction, and sorted and showed as published that day."""
    _serve(monkeypatch, _Answer(_atom(CORRECTED_LATER)))

    (post,) = etl.fetch_google_ai_blog()

    assert post["published"] == "2026-12-04T17:30:00+00:00"  # the day it went out, not the day it was corrected


def test_an_entry_with_no_date_of_publication_keeps_the_date_of_its_last_change(monkeypatch: pytest.MonkeyPatch) -> None:
    """The second post of the Atom fixture carries ``updated`` alone: it is its date, as before."""
    _serve(monkeypatch, _Answer(_atom(ATOM_SECOND)))

    (post,) = etl.fetch_google_ai_blog()

    assert post["published"] == "2026-12-03T09:00:00-05:00"


# --- The zone of a date that names UTC (T-390) ---

# How the feed dates ten o'clock in UTC by the name of the zone. The module read such an RSS date through ``%Z`` too: it drops the zone of ``GMT``, and does not know ``UT``.
TEN_UTC = [pytest.param("Sat, 05 Dec 2026 10:00:00 GMT", id="GMT"), pytest.param("Sat, 05 Dec 2026 10:00:00 UT", id="UT")]
CLOCKS = [pytest.param(madrid_clock, id="madrid"), pytest.param(utc_clock, id="utc")]  # the zone of the machine: the container's, and the runner of CI's
THE_DAY_AFTER = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize("clock", CLOCKS)
@pytest.mark.parametrize("dated_ten", TEN_UTC)
def test_an_entry_dated_gmt_or_ut_keeps_its_zone_and_is_the_newer_one_whatever_the_zone_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path, clock: Callable[[datetime], type[datetime]], dated_ten: str) -> None:
    """A post the feed dated ten in UTC by the name of the zone is newer than one dated with an offset at half past nine, in its stamp and in a search (T-390).

    ``GMT`` gave a stamp without its zone, and ``UT`` stayed as the feed wrote it. The search service takes a stamp without a zone as UTC (T-390), and cannot
    read the other one at all: that post ranked last.
    """
    _serve(monkeypatch, _Answer(_rss(_story("Dated half past nine", "https://example.test/dated/half-past-nine", "Sat, 05 Dec 2026 09:30:00 +0000"), _story("Dated ten", "https://example.test/dated/ten", dated_ten))))
    monkeypatch.setattr(etl, "datetime", clock(THE_DAY_AFTER))  # the clock of the run

    etl.main()

    saved = _saved(root)
    monkeypatch.setattr(datetime_utils, "datetime", clock(THE_DAY_AFTER))  # the clock of the search service
    assert [result["title"] for result in ContentSearchIndex(data_dir=root / "data").search("dated")] == ["Dated ten", "Dated half past nine"]
    assert [(post["title"], post["published"]) for post in saved] == [("Dated half past nine", "2026-12-05T09:30:00+00:00"), ("Dated ten", "2026-12-05T10:00:00+00:00")]
