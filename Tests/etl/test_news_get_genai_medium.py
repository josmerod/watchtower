"""Medium Generative AI (``news_get_genai_medium``): the feeds are asked for with ``requests`` and read by ``feedparser`` from bytes (T-374).

Twelve tag feeds are combined into one output. Until the change ``feedparser.parse`` made the request itself, and it raises
for neither an HTTP error nor a connection never made: a dead feed came back as a feed without entries, and nothing held a
timeout on the socket. Now a failed request is logged with its cause (the HTTP status, or the class of the exception: never
the address) and is worth another attempt when it is a connection error, a timeout, a 429 or a 5xx; any other 4xx, and an
answer that carries a challenge, are not. An empty feed is an answer, not a failure: it is asked for once. A feed that stays
unread costs that feed alone: a run fails only when no feed gave an article, and then the previous files are kept
(T-362 / T-363).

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
from src.etl.news import news_get_genai_medium as etl
from src.utils import file_system
from Tests.etl.clocks import madrid_clock

FEEDS = list(etl.RSS_URLS)  # what the module asks, in its order
URLS = FEEDS
PUBLISHED = "Thu, 27 Aug 2026 03:37:19 -0500"
PREVIOUS = b'[{"title": "yesterday"}]\n'
NAMES = ["medium_genai.csv", "medium_genai.json"]
NOTHING = "Medium Generative AI ETL read nothing"
PAUSES_PER_DEAD_FEED = [5, 5]  # the pause before the second and the third attempt
PAUSES_AROUND: list[float] = []  # and nothing between two feeds
CHALLENGE_HEADERS = {"cf-mitigated": "challenge", "Content-Type": "text/html"}
CHALLENGE_PAGE = b"<html><head><title>Just a moment...</title></head><body></body></html>"
# What the connection does when it fails: refused, cut while the answer is read, never answered. Each one raises its own class.
CONNECTION_FAILURES = [requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError]
# What no attempt can mend: the address is wrong, the answer cannot be decoded.
HOPELESS_REQUESTS = [requests.exceptions.TooManyRedirects, requests.exceptions.InvalidURL, requests.exceptions.ContentDecodingError]


def label(url: str) -> str:
    """What names the feed in the log of the module: its host and its tag (twelve feeds live on the same host)."""
    return f"medium.com, tag {_tag(url)}"


def _tag(url: str) -> str:
    """The tag of a Medium feed: the last stretch of its address."""
    return url.rsplit("/", 1)[-1]


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed: one ``<item>`` per argument, and a channel with nothing when there is none."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>Medium</title><link>https://medium.com/</link><description>stories</description>'
        + "".join(items)
        + "</channel></rss>"
    ).encode()


def _item(title: str, link: str, published: str = PUBLISHED, description: str = "A summary", author: str = "", tags: tuple[str, ...] = (), guid: str = "") -> str:
    creator = f"<dc:creator>{author}</dc:creator>" if author else ""
    categories = "".join(f"<category>{tag}</category>" for tag in tags)
    return f'<item><title>{title}</title><link>{link}</link><guid isPermaLink="false">{guid or link}</guid>{categories}{creator}<pubDate>{published}</pubDate><description>{description}</description></item>'


# Three feeds of twelve, in a known order; every other one holds a story of its own (``DOCUMENTS``). The first declares no
# encoding, so the character set comes from the answer's Content-Type, and its first link is relative, so it is completed from
# where the document came from; its first story has an author and a tag, its second neither. The second repeats the title of
# that second story under another link: the module keeps a story once, under the first feed that gave it.
DOCUMENTS_TEXT = (
    (
        '<?xml version="1.0"?>\n<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">\n<channel>\n  <title>Medium - generative-ai</title>\n  <link>https://medium.com/</link>\n  <description>stories</description>\n'
        '  <item><title>Third: café &amp; code</title><link>/p/third</link><guid isPermaLink="false">medium://p/third</guid><category>llm</category><dc:creator>Ada Lovelace</dc:creator><pubDate>Fri, 04 Dec 2026 17:30:00 +0000</pubDate><description>A plain summary.</description></item>\n'
        '  <item><title>Second: una ni&#241;a</title><link>https://medium.com/p/second</link><guid isPermaLink="false">medium://p/second</guid><pubDate>Thu, 03 Dec 2026 09:00:00 GMT</pubDate><description>Body two</description></item>\n'
        "</channel>\n</rss>\n"
    ),
    (
        '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">\n<channel>\n  <title>Medium - llm</title>\n  <link>https://medium.com/</link>\n  <description>stories</description>\n'
        '  <item><title>Second: una ni&#241;a</title><link>https://medium.com/p/second-again</link><guid isPermaLink="false">medium://p/second-again</guid><pubDate>Thu, 03 Dec 2026 10:00:00 GMT</pubDate><description>The same story</description></item>\n'
        '  <item><title>A story of llm</title><link>https://medium.com/p/llm</link><guid isPermaLink="false">medium://p/llm</guid><pubDate>Wed, 02 Dec 2026 23:15:00 +0100</pubDate><description>Body of llm</description></item>\n'
        "</channel>\n</rss>\n"
    ),
    (
        '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">\n<channel>\n  <title>Medium - genai</title>\n  <link>https://medium.com/</link>\n  <description>stories</description>\n'
        '  <item><title>First</title><link>https://medium.com/p/first</link><guid isPermaLink="false">medium://p/first</guid><pubDate>Tue, 01 Dec 2026 08:00:00 -0500</pubDate><description>Body one</description></item>\n'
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


DOCUMENTS = {url: _Answer(_rss(_item(f"Story of {_tag(url)}", f"https://medium.com/p/{_tag(url)}"))) for url in URLS}  # what each feed answers
DOCUMENTS.update(zip(URLS, [_Answer(text.encode()) for text in DOCUMENTS_TEXT], strict=False))  # the first three: the documents above
DEFAULT = _Answer(_rss())  # a feed without entries
DEAD: set[str] = set()  # for ``capture.py``: the addresses its fake server refuses


def records(root: Path) -> list[list[Any]]:
    """What a run saves for the documents above, in the shape of ``saved``."""
    etl.main()
    return saved(root)


def records_first_feed_dead(root: Path) -> list[list[Any]]:
    """What a run saves while its first feed is dead (``capture.py`` refuses the addresses in ``DEAD``)."""
    return records(root)


GOLDEN = [
    [
        "Third: café & code",
        "https://medium.com/p/third",
        "medium.com",
        "Fri, 04 Dec 2026 17:30:00 +0000",
        "A plain summary.",
        {"api_source": "medium_rss", "medium_id": "medium://p/third", "author": "Ada Lovelace", "tags": ["llm"], "summary": "A plain summary.", "feed_source": "https://medium.com/feed/tag/generative-ai"},
    ],
    [
        "Second: una niña",
        "https://medium.com/p/second",
        "medium.com",
        "Thu, 03 Dec 2026 09:00:00 GMT",
        "Body two",
        {"api_source": "medium_rss", "medium_id": "medium://p/second", "author": "", "tags": [], "summary": "Body two", "feed_source": "https://medium.com/feed/tag/generative-ai"},
    ],
    [
        "A story of llm",
        "https://medium.com/p/llm",
        "medium.com",
        "Wed, 02 Dec 2026 23:15:00 +0100",
        "Body of llm",
        {"api_source": "medium_rss", "medium_id": "medium://p/llm", "author": "", "tags": [], "summary": "Body of llm", "feed_source": "https://medium.com/feed/tag/llm"},
    ],
    [
        "First",
        "https://medium.com/p/first",
        "medium.com",
        "Tue, 01 Dec 2026 08:00:00 -0500",
        "Body one",
        {"api_source": "medium_rss", "medium_id": "medium://p/first", "author": "", "tags": [], "summary": "Body one", "feed_source": "https://medium.com/feed/tag/genai"},
    ],
    [
        "Story of agents",
        "https://medium.com/p/agents",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/agents", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/agents"},
    ],
    [
        "Story of ai",
        "https://medium.com/p/ai",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/ai", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/ai"},
    ],
    [
        "Story of prompt-engineering",
        "https://medium.com/p/prompt-engineering",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/prompt-engineering", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/prompt-engineering"},
    ],
    [
        "Story of data-science",
        "https://medium.com/p/data-science",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/data-science", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/data-science"},
    ],
    [
        "Story of machine-learning",
        "https://medium.com/p/machine-learning",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/machine-learning", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/machine-learning"},
    ],
    [
        "Story of deep-learning",
        "https://medium.com/p/deep-learning",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/deep-learning", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/deep-learning"},
    ],
    [
        "Story of natural-language-processing",
        "https://medium.com/p/natural-language-processing",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {
            "api_source": "medium_rss",
            "medium_id": "https://medium.com/p/natural-language-processing",
            "author": "",
            "tags": [],
            "summary": "A summary",
            "feed_source": "https://medium.com/feed/tag/natural-language-processing",
        },
    ],
    [
        "Story of computer-vision",
        "https://medium.com/p/computer-vision",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/computer-vision", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/computer-vision"},
    ],
    [
        "Story of nlp",
        "https://medium.com/p/nlp",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/nlp", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/nlp"},
    ],
]  # captured on the unchanged module, through feedparser's own fetch, before T-374

GOLDEN_FIRST_FEED_DEAD = [
    [
        "Second: una niña",
        "https://medium.com/p/second-again",
        "medium.com",
        "Thu, 03 Dec 2026 10:00:00 GMT",
        "The same story",
        {"api_source": "medium_rss", "medium_id": "medium://p/second-again", "author": "", "tags": [], "summary": "The same story", "feed_source": "https://medium.com/feed/tag/llm"},
    ],
    [
        "A story of llm",
        "https://medium.com/p/llm",
        "medium.com",
        "Wed, 02 Dec 2026 23:15:00 +0100",
        "Body of llm",
        {"api_source": "medium_rss", "medium_id": "medium://p/llm", "author": "", "tags": [], "summary": "Body of llm", "feed_source": "https://medium.com/feed/tag/llm"},
    ],
    [
        "First",
        "https://medium.com/p/first",
        "medium.com",
        "Tue, 01 Dec 2026 08:00:00 -0500",
        "Body one",
        {"api_source": "medium_rss", "medium_id": "medium://p/first", "author": "", "tags": [], "summary": "Body one", "feed_source": "https://medium.com/feed/tag/genai"},
    ],
    [
        "Story of agents",
        "https://medium.com/p/agents",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/agents", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/agents"},
    ],
    [
        "Story of ai",
        "https://medium.com/p/ai",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/ai", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/ai"},
    ],
    [
        "Story of prompt-engineering",
        "https://medium.com/p/prompt-engineering",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/prompt-engineering", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/prompt-engineering"},
    ],
    [
        "Story of data-science",
        "https://medium.com/p/data-science",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/data-science", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/data-science"},
    ],
    [
        "Story of machine-learning",
        "https://medium.com/p/machine-learning",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/machine-learning", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/machine-learning"},
    ],
    [
        "Story of deep-learning",
        "https://medium.com/p/deep-learning",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/deep-learning", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/deep-learning"},
    ],
    [
        "Story of natural-language-processing",
        "https://medium.com/p/natural-language-processing",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {
            "api_source": "medium_rss",
            "medium_id": "https://medium.com/p/natural-language-processing",
            "author": "",
            "tags": [],
            "summary": "A summary",
            "feed_source": "https://medium.com/feed/tag/natural-language-processing",
        },
    ],
    [
        "Story of computer-vision",
        "https://medium.com/p/computer-vision",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/computer-vision", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/computer-vision"},
    ],
    [
        "Story of nlp",
        "https://medium.com/p/nlp",
        "medium.com",
        "Thu, 27 Aug 2026 03:37:19 -0500",
        "A summary",
        {"api_source": "medium_rss", "medium_id": "https://medium.com/p/nlp", "author": "", "tags": [], "summary": "A summary", "feed_source": "https://medium.com/feed/tag/nlp"},
    ],
]  # captured the same way: the first feed dead, the others read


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
        raise AssertionError("the Medium Generative AI tests never touch the network")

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
    """The two files of the last good run. A failed run must leave every one as it is."""
    folder = root / "data" / "medium_genai"
    folder.mkdir(parents=True)
    for name in NAMES:
        (folder / name).write_bytes(PREVIOUS)
    return folder


def _assert_kept(folder: Path) -> None:
    assert sorted(path.name for path in folder.iterdir()) == NAMES  # nothing was written next to them
    for name in NAMES:
        assert (folder / name).read_bytes() == PREVIOUS


def saved(root: Path) -> list[list[Any]]:
    """The articles of the run, in the shape of ``records``."""
    articles = json.loads((root / "data" / "medium_genai" / "medium_genai.json").read_text(encoding="utf-8"))
    return [
        [article["title"], article["url"], article["source"], article["published_at"], article["summary"], {key: value for key, value in article["metadata"].items() if key != "processed_at"}]
        for article in articles
    ]


def test_good_feeds_are_saved_as_the_records_of_before(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """Same titles, links, dates, sources, summaries and order in the file as while feedparser fetched the feeds itself (T-374)."""
    _serve(monkeypatch, DEFAULT, **DOCUMENTS)

    etl.main()

    assert saved(root) == GOLDEN
    articles = json.loads((root / "data" / "medium_genai" / "medium_genai.json").read_text(encoding="utf-8"))
    assert all(set(article) == {"title", "url", "source", "published_at", "summary", "metadata"} and article["metadata"]["api_source"] == "medium_rss" for article in articles)
    folder = root / "data" / "medium_genai"
    assert (folder / "medium_genai.csv").read_bytes() != PREVIOUS and sorted(path.name for path in folder.iterdir()) == NAMES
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
    """The first feed fails three times and the others are read: the cause is in the log, and the run saves the rest."""
    dead, *rest = URLS
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {dead: requests.exceptions.ConnectionError("the wire was cut")}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == [dead] * 3 + rest
    assert sleeps == PAUSES_PER_DEAD_FEED + PAUSES_AROUND * len(URLS)
    assert _every_failure(caplog) == [f"Error fetching {label(dead)} after 3 attempts: ConnectionError"]  # the dead feed alone
    _assert_no_address(caplog.records)
    assert saved(root) == GOLDEN_FIRST_FEED_DEAD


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
    """The first feed refuses and the others are read: the cause is in the log, and the run saves the rest."""
    dead, *rest = URLS
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {dead: _dead(status)}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == [dead, *rest]  # asked once, then on to the next feed
    assert sleeps == PAUSES_AROUND * len(URLS)
    assert _every_failure(caplog) == [f"Error fetching {label(dead)} after 1 attempt: HTTP {status}"]
    _assert_no_address(caplog.records)
    assert saved(root) == GOLDEN_FIRST_FEED_DEAD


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
    """The first feed is empty: asked once, with no pause of a retry, and the run saves the rest."""
    empty, *_ = URLS
    calls = _serve(monkeypatch, DEFAULT, **(DOCUMENTS | {empty: DEFAULT}))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [call["url"] for call in calls] == URLS  # the empty feed too is asked once, like the others
    assert sleeps == PAUSES_AROUND * len(URLS)
    assert _every_failure(caplog) == []  # an empty feed is not a failed request
    assert saved(root) == GOLDEN_FIRST_FEED_DEAD


TITLE = "Agents that check their own work"
LINK = "https://medium.com/@ada/agents-that-check-their-own-work-abc123"
GUID = "medium://p/abc123"


def _one_entry() -> _Answer:
    """What a feed with the one story of the first tests of the module answers."""
    return _Answer(_rss(_item(TITLE, LINK, author="Ada Lovelace", tags=("llm",), description="A plain summary.", guid=GUID)))


def _articles(root: Path) -> list[dict[str, Any]]:
    return json.loads((root / "data" / "medium_genai" / "medium_genai.json").read_text(encoding="utf-8"))


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """The first feed gives one article, the other eleven nothing: the article is saved as before."""
    _serve(monkeypatch, DEFAULT, **{URLS[0]: _one_entry()})

    etl.main()

    (article,) = _articles(root)
    assert article["title"] == TITLE and article["url"] == LINK
    assert article["source"] == "medium.com" and article["published_at"] == PUBLISHED and article["summary"] == "A plain summary."
    metadata = {key: value for key, value in article["metadata"].items() if key != "processed_at"}
    assert metadata == {"api_source": "medium_rss", "medium_id": GUID, "author": "Ada Lovelace", "tags": ["llm"], "summary": "A plain summary.", "feed_source": URLS[0]}
    directory = root / "data" / "medium_genai"
    assert sorted(path.name for path in directory.iterdir()) == NAMES
    csv_text = (directory / "medium_genai.csv").read_text(encoding="utf-8")
    assert csv_text.startswith("title,url,source,published_at,summary,metadata") and TITLE in csv_text


@pytest.mark.parametrize("broken", ["raises", "no entries"])
def test_one_feed_failing_is_logged_and_the_others_are_saved(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, sleeps: list[float], broken: str) -> None:
    """One feed dead, another read: a run that reads something is saved and ends well, as before."""
    failure: Any = requests.exceptions.ConnectionError("the wire was cut") if broken == "raises" else _Answer(_rss())
    _serve(monkeypatch, DEFAULT, **{URLS[0]: failure, URLS[1]: _one_entry()})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    expected = f"Error fetching {label(URLS[0])} after 3 attempts: ConnectionError" if broken == "raises" else f"No entries found in RSS feed from {label(URLS[0])}"
    assert expected in caplog.text  # an empty feed is named as a failed one is: by its label, never by its address (T-418)
    _assert_no_address(caplog.records)
    (article,) = _articles(root)
    assert article["title"] == TITLE and article["metadata"]["feed_source"] == URLS[1]


def test_the_cause_of_a_run_that_read_nothing_names_the_number_of_feeds_asked(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The number is counted, not typed (T-381): until now the message said twelve feeds, whatever the module held."""
    _serve(monkeypatch, DEFAULT)
    monkeypatch.setattr(etl, "RSS_URLS", ["https://a.example/feed", "https://b.example/feed"])

    with pytest.raises(RuntimeError, match=f"{NOTHING}: no entries from any of its 2 feeds") as caught:
        etl.main()

    assert str(caught.value).endswith("; nothing was saved and the previous files are kept")


def test_the_stamp_of_the_run_names_the_instant_in_utc_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """``processed_at`` is the instant of the run in UTC (T-390): it was the hour of Madrid, the zone of the container, without a zone."""
    _serve(monkeypatch, DEFAULT, **{URLS[0]: _one_entry()})
    monkeypatch.setattr(etl, "datetime", madrid_clock(datetime(2026, 12, 5, 12, 0, tzinfo=UTC)))

    etl.main()

    (article,) = _articles(root)
    assert article["metadata"]["processed_at"] == "2026-12-05T12:00:00+00:00"


def test_a_feed_whose_first_entry_is_titled_just_a_moment_is_read(monkeypatch: pytest.MonkeyPatch, root: Path, sleeps: list[float]) -> None:
    """No title says a challenge (T-392): an answer that is a feed, by its status and its content type, is read. Until now the first
    4,000 bytes of the document were searched for "<title>Just a moment", and a feed whose channel or first entry began so was
    refused as Cloudflare's interstitial: every feed was, and the run read nothing."""
    _serve(monkeypatch, _Answer(_rss(_item("Just a moment of quiet among the headlines", LINK), _item("A story", f"{LINK}/again"))))

    etl.main()

    assert {record[0] for record in saved(root)} == {"Just a moment of quiet among the headlines", "A story"}
    assert sleeps == []  # nothing to try again: every feed was read at the first attempt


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

    (line, *_) = [record for record in caplog.records if record.getMessage().startswith("Error in Medium Generative AI ETL process: ")]
    assert logging.Formatter("%(message)s").format(line) == "Error in Medium Generative AI ETL process: OSError"


class _Unreadable:
    """An entry no reader can look at: every lookup raises, with the address in the message."""

    def __getattr__(self, name: str) -> Any:
        raise TypeError(MARK)

    def get(self, key: str, default: Any = None) -> Any:
        raise TypeError(MARK)


def test_the_line_of_an_entry_that_cannot_be_parsed_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, sleeps: list[float]) -> None:
    """An entry the reader cannot look at costs its feed alone, as before. The line that says so interpolated the error."""
    feed = feedparser.parse(_rss(_item("A story", LINK)))
    feed.entries = [_Unreadable()]
    monkeypatch.setattr(etl, "_fetch_feed", lambda *args, **kwargs: feed)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl.get_medium_genai_data() == []

    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == ["Error parsing RSS entry: TypeError"] * len(FEEDS)  # once per feed: each one gave that entry
    assert MARK not in "\n".join(record.getMessage() for record in caplog.records)


def test_the_line_of_an_article_that_cannot_be_processed_names_the_type_of_the_error_and_never_its_message(caplog: pytest.LogCaptureFixture) -> None:
    """An article the reader cannot look at is left out, as before. The line that says so interpolated the error."""
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl.process_medium_articles([_Unreadable()]) == []

    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == ["Error processing article: TypeError"]
    assert MARK not in "\n".join(record.getMessage() for record in caplog.records)
